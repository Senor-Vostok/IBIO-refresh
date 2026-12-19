import asyncio
import logging
import os
import re
import sqlite3
import json
from html import unescape
from urllib.request import urlopen
from urllib.parse import urlencode
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field, replace
from urllib.parse import parse_qs, urlsplit

import discord
import imageio_ffmpeg
import yt_dlp
from pathlib import Path
import nodejs_wheel

log = logging.getLogger("ibio")
slots = asyncio.Semaphore(2)


@dataclass(frozen=True)
class Track:
    url: str
    title: str
    duration: int = 0
    cover: str = ""
    stream_url: str = field(default="", repr=False, compare=False)
    valid_until: float = field(default=0, repr=False, compare=False)

    playback_url: str = ""

    @property
    def platform(self):
        host = urlsplit(self.url).hostname or ""
        if host.startswith("music.yandex."):
            return "Яндекс Музыка"
        return {"open.spotify.com": "Spotify", "music.youtube.com": "YouTube Music",
                "soundcloud.com": "SoundCloud"}.get(host, "YouTube")

    def with_origin(self, link, title, cover):
        return replace(self, url=link, title=title, cover=cover,
                       playback_url=self.playback_url or self.url)


def original_link(query, target):
    """Build the public link from validated IDs, without share tokens."""
    if target.startswith("https://song.link/s/"):
        return "https://open.spotify.com/track/" + target.rsplit("/", 1)[1]
    raw = query.strip()
    parts = urlsplit(raw if "://" in raw else "https://" + raw)
    if target.startswith("https://song.link/ya/"):
        return f"https://{parts.hostname}{parts.path}"
    if parts.hostname == "music.youtube.com":
        return target.replace("www.youtube.com", "music.youtube.com")
    return target


def normalize(query):
    query = query.strip()
    if not query or len(query) > 400:
        raise ValueError("Введите название или ссылку на трек до 400 символов.")
    if query.startswith("spotify:track:"):
        query = "https://open.spotify.com/track/" + query[14:]
    if query.startswith(("youtu.be/", "youtube.com/", "www.youtube.com/", "open.spotify.com/",
                         "music.yandex.ru/", "music.youtube.com/")):
        query = "https://" + query
    if "://" not in query:
        provider = os.getenv("IBIO_SEARCH", "yt")
        if query[:3].lower() in ("sc:", "yt:"):
            provider, query = query[:2].lower(), query[3:].strip()
        if not query or provider not in ("sc", "yt"):
            raise ValueError("Укажите название после sc: или yt:")
        return provider + "search1:" + query
    parts = urlsplit(query)
    path = parts.path.strip("/").split("/")
    if parts.hostname == "open.spotify.com":
        match = re.fullmatch(r"/(?:intl-[a-zA-Z-]+/)?track/([a-zA-Z0-9]{22})/?", parts.path)
        if not match:
            raise ValueError("Нужна ссылка на один трек Spotify.")
        return "https://song.link/s/" + match[1]
    if parts.hostname in ("music.yandex.ru", "music.yandex.com", "music.yandex.kz", "music.yandex.by"):
        match = re.fullmatch(r"/(?:album/[0-9]+/)?track/([0-9]{1,14})/?", parts.path)
        if not match:
            raise ValueError("Нужна ссылка на один трек Яндекс Музыки.")
        return "https://song.link/ya/" + match[1]
    if parts.hostname in ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"):
        if len(path) != 2 or not all(re.fullmatch(r"[a-zA-Z0-9_-]+", item) for item in path):
            raise ValueError("Нужна ссылка на один трек SoundCloud.")
        return "https://soundcloud.com/" + "/".join(path)
    video = ""
    if parts.hostname == "youtu.be":
        video = path[0]
    elif parts.hostname in ("youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com"):
        if path == ["watch"]:
            video = parse_qs(parts.query).get("v", [""])[0]
        elif len(path) == 2 and path[0] in ("shorts", "live", "embed"):
            video = path[1]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video):
        raise ValueError("Нужна ссылка на трек YouTube, Spotify, Яндекс Музыки или SoundCloud.")
    return "https://www.youtube.com/watch?v=" + video


class Quiet:
    def debug(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


class SourceError(ValueError):
    def __init__(self, source, error):
        detail = str(error).lower()
        reason = "unavailable"
        if "confirm you" in detail or "sign in" in detail or "login required" in detail:
            reason = "login"
        elif "429" in detail:
            reason = "limit"
        elif "private video" in detail:
            reason = "private"
        self.source = source
        log.warning("Source failure: %s (%s)", source, reason)
        super().__init__({
            "login": f"{source} запрашивает вход для воспроизведения.",
            "limit": f"{source} временно ограничил запросы с сервера.",
            "private": "Автор ограничил доступ к видео.",
            "unavailable": f"Не удалось получить аудио с {source}."
        }[reason])


def youtube_title(link):
    link = normalize(link)
    if not link.startswith("https://www.youtube.com/watch?"):
        return ""
    try:
        with urlopen("https://www.youtube.com/oembed?" + urlencode({"format": "json", "url": link}),
                     timeout=4) as response:
            title = json.loads(response.read(32768))["title"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return title[:150] if isinstance(title, str) else ""


def alternatives(title):
    cleaned = re.sub(r"(?i)[(\[][^)\]]*(?:official|lyrics|music video|visualizer|клип)[^)\]]*[)\]]", "", title)
    query = " ".join(cleaned.split()) or title
    with yt_dlp.YoutubeDL(dict(quiet=True, logger=Quiet(), cachedir=False, socket_timeout=5,
                              retries=0, extractor_retries=0, extract_flat="in_playlist")) as dl:
        data = dl.extract_info("scsearch5:" + query[:150], download=False)
        results = []
        for item in data.get("entries") or []:
            if not item or not item.get("title"):
                continue
            try:
                url = normalize(item.get("webpage_url") or "")
            except ValueError:
                continue
            if url.startswith("https://soundcloud.com/"):
                results.append(Track(url, item["title"][:150], int(item.get("duration") or 0)))
        return results[:5]


def song_info(link):
    # Only canonical song.link paths built from validated track IDs reach here.
    if not re.fullmatch(r"https://song\.link/(?:s/[a-zA-Z0-9]{22}|ya/[0-9]{1,14})", link):
        raise ValueError("Некорректная ссылка на трек.")
    try:
        with urlopen(link, timeout=6) as response:
            html = response.read(256000).decode("utf-8", "replace")
    except OSError:
        raise ValueError("Songlink недоступен. Укажите исполнителя и название через yt:.") from None
    match = re.search(r"<title[^>]*>([^<]+)</title>", html, re.I)
    title, _, artist = unescape(match[1] if match else "").rpartition(" by ")
    if not artist.strip() or not title.strip():
        raise ValueError("Не удалось определить трек. Укажите исполнителя и название через yt:.")
    image = re.search(r'<meta property="og:image" content="(https://[^"]+)"', html, re.I)
    cover = unescape(image[1]) if image and len(image[1]) < 2048 else ""
    return title.strip()[:150], artist.strip()[:120], cover


def select_recording(entries, title, artist):
    def words(value):
        return set(re.findall(r"[^_\W]+", value.casefold().replace("ё", "е")))

    for item in entries:
        if not item:
            continue
        tags = words(item.get("title") or "") | words(item.get("uploader") or item.get("channel") or "")
        if not tags.intersection(words(artist)):
            continue
        if not words(title) or len(tags & words(title)) < len(words(title)) * 0.75:
            continue
        variants = {"cover", "remix", "karaoke", "slowed", "sped", "кавер", "ремикс", "live"}
        if (tags & variants) - words(title + " " + artist):
            continue
        return item
    raise ValueError("Не нашёл совпадения на YouTube. Попробуйте /play с названием трека.")


def extract(query, stream):
    target = normalize(query)
    origin = original_link(query, target) if target.startswith("https://") else None
    song = song_info(target) if target.startswith("https://song.link/") else None
    if song:
        target = f"ytsearch5:{song[1]} {song[0]} audio"
    soundcloud = target.startswith(("scsearch1:", "https://soundcloud.com/"))
    options = dict(quiet=True, logger=Quiet(), noplaylist=True, cachedir=False,
                   socket_timeout=12, retries=1, extractor_retries=1,
                   js_runtimes={"node": {"path": str(Path(nodejs_wheel.__file__).parent / "bin" / "node")}},
                   format="bestaudio" if soundcloud else (
                       "bestaudio[protocol^=m3u8]/bestaudio[protocol=https]/"
                       "best[protocol^=m3u8][height<=360]/best[protocol=https]"),
                   extract_flat=False if stream else "in_playlist")
    if not soundcloud:
        options["source_address"] = "0.0.0.0"
    with yt_dlp.YoutubeDL(options) as dl:
        try:
            data = dl.extract_info(target, download=False)
        except yt_dlp.utils.DownloadError as error:
            raise SourceError("SoundCloud" if soundcloud else "YouTube", error) from None
        if "entries" in data:
            if song:
                title, artist, cover = song
                selected = select_recording(data["entries"], title, artist)
                recording = extract("https://youtu.be/" + selected["id"], stream)
                if stream:
                    return recording
                return recording.with_origin(origin, f"{artist} — {title}"[:240], cover)
            data = next(iter(data["entries"]), None)
        if not data:
            raise ValueError("Ничего не найдено.")
        url = ""
        if stream or target.startswith("https://"):
            url = data["url"]
            parsed = urlsplit(url)
            domains = (".sndcdn.com", ".soundcloud.cloud", ".soundcloud.com") if soundcloud else (".googlevideo.com",)
            if parsed.scheme != "https" or not (parsed.hostname or "").endswith(domains):
                raise ValueError("Недоступный источник аудио.")
            if stream:
                return url
        link = data["webpage_url"] if soundcloud else "https://youtu.be/" + data["id"]
        covers = [data.get("thumbnail")] + [
            t.get("url") for t in reversed(data.get("thumbnails") or [])]
        cover = next((u for u in covers if u and u.startswith("https://") and len(u) < 2048), "")
        return Track(origin or normalize(link), data["title"][:150], int(data.get("duration") or 0), cover,
                     url, time.monotonic() + 60)


async def resolve(query, stream=False):
    async with slots:
        start = time.monotonic()
        result = await asyncio.to_thread(extract, query, stream)
        log.info("Resolved %s in %.2fs", "stream" if stream else "track", time.monotonic() - start)
        return result


class OpusStream(discord.FFmpegOpusAudio):
    first = None

    def prime(self):
        # Ogg headers are metadata, not frames for Discord's voice transport.
        frame = super().read()
        while frame.startswith((b"OpusHead", b"OpusTags")):
            frame = super().read()
        if not frame:
            raise RuntimeError("Empty audio stream")
        self.first = frame

    def read(self):
        if self.first is not None:
            frame, self.first = self.first, None
            return frame
        return super().read()


class VoiceTimeout(TimeoutError):
    pass


async def wait_voice(voice):
    state = voice._connection
    try:
        async with asyncio.timeout(6):
            while state.dave_protocol_version and not state.can_encrypt:
                await asyncio.sleep(0.05)
    except TimeoutError as error:
        raise VoiceTimeout("Discord не завершил настройку голосового соединения. Повторите /play.") from error
    log.info("Voice ready, DAVE version %s", state.dave_protocol_version)


def audio(url):
    with open(os.devnull, "wb") as sink:
        return OpusStream(
            url, executable=imageio_ffmpeg.get_ffmpeg_exe(), stderr=sink,
            before_options="-nostdin -rw_timeout 15000000 -reconnect 1 -reconnect_delay_max 4",
            options="-vn -threads 1 -frame_duration 20 -page_duration 20000 -flush_packets 1", bitrate=96)


def favorites(user, track=None, page=0):
    with closing(sqlite3.connect(os.getenv("IBIO_DB", "favorites.db"))) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS likes
                   (user INTEGER, url TEXT, title TEXT, UNIQUE(user,url))""")
        if track:
            db.execute("INSERT OR IGNORE INTO likes VALUES (?,?,?)", (user, track.url, track.title))
        return [Track(*row) for row in db.execute(
            "SELECT url,title FROM likes WHERE user=? ORDER BY rowid DESC LIMIT 26 OFFSET ?",
            (user, page * 25))]


class Player:
    def __init__(self):
        self.changed = lambda: None
        self.lock = asyncio.Lock()
        self.queue = deque()
        self.current = None
        self.repeat = False
        self.task = None
        self.voice = None

    async def enqueue(self, channel, track, send):
        async with self.lock:
            if len(self.queue) >= 50:
                raise ValueError("Очередь заполнена.")
            if self.voice and self.voice.channel != channel:
                raise ValueError("Бот занят в другом канале.")
            if not self.voice:
                self.voice = await channel.connect(timeout=15, reconnect=False, self_deaf=True)
            self.queue.append((track, send))
            if not self.task:
                self.task = asyncio.create_task(self.run())

    async def clear(self):
        async with self.lock:
            if self.task:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
            await self.disconnect()

    async def disconnect(self):
        voice, self.voice = self.voice, None
        self.current = self.task = None
        self.repeat = False
        self.queue.clear()
        self.changed()
        if voice:
            await voice.disconnect(force=True)

    async def run(self):
        while True:
            async with self.lock:
                if not self.queue or not self.voice.is_connected():
                    await self.disconnect()
                    return
                self.current, send = self.queue.popleft()
                self.changed()
            try:
                start = time.monotonic()
                url = self.current.stream_url if start < self.current.valid_until else ""
                if not url:
                    url = await resolve(self.current.playback_url or self.current.url, True)
                loop = asyncio.get_running_loop()
                done = loop.create_future()

                def finish(error, future=done):
                    loop.call_soon_threadsafe(lambda: None if future.done() else future.set_result(error))

                source = audio(url)
                try:
                    await asyncio.wait_for(asyncio.to_thread(source.prime), timeout=15)
                    await wait_voice(self.voice)
                    self.voice.play(source, after=finish)
                    log.info("Started audio in %.2fs", time.monotonic() - start)
                except BaseException:
                    source.cleanup()
                    raise
                self.changed()
                error = await done
                if error:
                    raise error
                if self.repeat:
                    self.queue.appendleft((self.current, send))
            except Exception as exc:
                self.repeat = False
                log.warning("Playback failed (%s)", type(exc).__name__)
                try:
                    if isinstance(exc, VoiceTimeout):
                        reason = str(exc)
                    elif isinstance(exc, SourceError):
                        reason = f"{exc} Попробуйте /play с названием трека."
                    else:
                        reason = "Не удалось воспроизвести трек. Попробуйте /play ещё раз."
                    await send(f"«{self.current.title}» — {reason}")
                except discord.HTTPException:
                    pass
