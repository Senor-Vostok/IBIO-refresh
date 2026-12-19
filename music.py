import asyncio
import logging
import os
import re
import sqlite3
import subprocess
from collections import deque
from contextlib import closing
from dataclasses import dataclass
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


def normalize(query):
    query = query.strip()
    if not query or len(query) > 400:
        raise ValueError("Введите название или ссылку YouTube до 400 символов.")
    if query.startswith(("youtu.be/", "youtube.com/", "www.youtube.com/")):
        query = "https://" + query
    if "://" not in query:
        return "ytsearch1:" + query
    parts = urlsplit(query)
    path = parts.path.strip("/").split("/")
    video = ""
    if parts.hostname == "youtu.be":
        video = path[0]
    elif parts.hostname in ("youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com"):
        if path == ["watch"]:
            video = parse_qs(parts.query).get("v", [""])[0]
        elif len(path) == 2 and path[0] in ("shorts", "live", "embed"):
            video = path[1]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video):
        raise ValueError("Нужна ссылка на одно видео YouTube или название трека.")
    return "https://www.youtube.com/watch?v=" + video


class Quiet:
    def debug(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def extract(query, stream):
    options = dict(quiet=True, logger=Quiet(), noplaylist=True, cachedir=False,
                   socket_timeout=12, retries=1, extractor_retries=1,
                   js_runtimes={"node": {"path": str(Path(nodejs_wheel.__file__).parent / "bin" / "node")}},
                   format="bestaudio[protocol=https]/best[protocol=https]",
                   extract_flat=False if stream else "in_playlist")
    with yt_dlp.YoutubeDL(options) as dl:
        data = dl.extract_info(normalize(query), download=False)
        if "entries" in data:
            data = next(iter(data["entries"]), None)
        if not data:
            raise ValueError("Ничего не найдено.")
        if stream:
            url = data["url"]
            if not (urlsplit(url).hostname or "").endswith(".googlevideo.com"):
                raise ValueError("Недоступный источник аудио.")
            return url
        return Track(normalize("https://youtu.be/" + data["id"]), data["title"][:150])


async def resolve(query, stream=False):
    async with slots:
        return await asyncio.to_thread(extract, query, stream)


def audio(url):
    return discord.FFmpegOpusAudio(
        url, executable=imageio_ffmpeg.get_ffmpeg_exe(), stderr=subprocess.DEVNULL,
        before_options="-nostdin -rw_timeout 15000000 -reconnect 1 -reconnect_delay_max 4",
        options="-vn -threads 1", bitrate=96)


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
                self.voice = await channel.connect(timeout=15, reconnect=False)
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
        if voice:
            await voice.disconnect(force=True)

    async def run(self):
        while True:
            async with self.lock:
                if not self.queue or not self.voice.is_connected():
                    await self.disconnect()
                    return
                self.current, send = self.queue.popleft()
            try:
                url = await resolve(self.current.url, True)
                loop = asyncio.get_running_loop()
                done = loop.create_future()

                def finish(error, future=done):
                    loop.call_soon_threadsafe(lambda: None if future.done() else future.set_result(error))

                source = audio(url)
                try:
                    self.voice.play(source, after=finish)
                except Exception:
                    source.cleanup()
                    raise
                error = await done
                if error:
                    raise error
                if self.repeat:
                    self.queue.appendleft((self.current, send))
            except Exception as exc:
                self.repeat = False
                log.warning("Playback failed (%s)", type(exc).__name__)
                try:
                    await send(f"Не удалось воспроизвести «{self.current.title}». Проверьте доступность видео.")
                except discord.HTTPException:
                    pass
