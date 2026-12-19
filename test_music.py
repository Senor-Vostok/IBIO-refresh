import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import IBIO
from music import Track, Player, favorites, normalize


class Tests(unittest.IsolatedAsyncioTestCase):
    def test_commands(self):
        self.assertEqual({c.name for c in IBIO.tree.get_commands()}, {"play", "dis", "favorites", "panel"})

    def test_soundcloud(self):
        with patch.dict("os.environ", IBIO_SEARCH="sc"):
            self.assertEqual(normalize("song"), "scsearch1:song")
            self.assertEqual(normalize("yt: song"), "ytsearch1:song")
        self.assertEqual(normalize("sc: song"), "scsearch1:song")
        url = "https://soundcloud.com/artist/track"
        self.assertEqual(normalize(url + "?si=abc"), url)
        with self.assertRaises(ValueError):
            normalize(url + "/more")

    @patch.dict("os.environ", IBIO_SEARCH="yt")
    def test_inputs(self):
        self.assertEqual(normalize(" name "), "ytsearch1:name")
        self.assertEqual(normalize("https://youtu.be/abcdefghijk?t=42"),
                         normalize("https://music.youtube.com/watch?v=abcdefghijk&list=foo"))
        for bad in [" ", "https://127.0.0.1/x", "https://youtube.com.evil/watch?v=abcdefghijk", "file:///etc/hosts"]:
            with self.assertRaises(ValueError):
                normalize(bad)

    def test_storage(self):
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", IBIO_DB=d+"/test.db"):
            for n in range(27):
                favorites(1, Track(str(n), "test"))
            favorites(1, Track("0", "test"))
            self.assertEqual(len(favorites(1, page=1)), 2)
            self.assertFalse(favorites(2))

    async def asyncSetUp(self):
        self.p = Player()
        self.channel = Mock()
        self.voice = Mock(channel=self.channel, disconnect=AsyncMock())
        self.voice._connection.dave_protocol_version = 0
        self.channel.connect = AsyncMock(return_value=self.voice)
        self.send = AsyncMock()
        self.track = Track("url", "test")

    async def add(self):
        await self.p.enqueue(self.channel, self.track, self.send)

    async def test_queue(self):
        with patch("music.resolve", side_effect=[RuntimeError(), "ok", "ok"]), patch("music.audio"):
            await self.add()
            await self.add()
            await self.add()
            self.voice.play.side_effect = lambda src, after: after(None)
            await asyncio.wait_for(self.p.task, 2)
            self.send.assert_awaited_once()
            self.assertEqual(self.voice.play.call_count, 2)
            self.voice.disconnect.assert_awaited_once()

    async def test_repeat(self):
        def play(src, after):
            self.p.repeat = self.voice.play.call_count == 1
            after(None)
        self.voice.play.side_effect = play
        with patch("music.resolve"), patch("music.audio"):
            await self.add()
            await asyncio.wait_for(self.p.task, 2)
            self.assertEqual(self.voice.play.call_count, 2)

    async def test_clear(self):
        with patch("music.resolve"), patch("music.audio"):
            await self.add()
            await asyncio.sleep(0.03)
            with self.assertRaises(ValueError):
                await self.p.enqueue(Mock(), self.track, self.send)
            await self.p.clear()
            self.assertIsNone(self.p.current)
            self.assertIsNone(self.p.voice)
            self.assertFalse(self.p.queue)

    async def test_empty_panel_and_modal(self):
        view = IBIO.Panel(self.p)
        self.assertTrue(view.pause.disabled)
        self.assertFalse(view.search.disabled)
        self.assertEqual(len(view.to_components()), 2)
        self.assertEqual(IBIO.Search().query.max_length, 400)
        self.assertIn("Добавить", IBIO.card(self.p).description)

    async def test_paused_panel(self):
        self.p.voice = self.voice
        self.voice.is_paused.return_value = True
        self.p.current = Track("https://soundcloud.com/user/song", "Song", 3661, "https://example.com/art")
        self.p.repeat = True
        self.p.queue.extend((Track("url", str(n)), self.send) for n in range(50))
        card = IBIO.card(self.p)
        self.assertIn("1:01:01", card.description)
        self.assertEqual(card.thumbnail.url, self.p.current.cover)
        self.assertEqual(len(card.fields[0].value.splitlines()), 3)
        view = IBIO.Panel(self.p)
        self.assertEqual(view.pause.label, "Продолжить")
        self.assertFalse(view.queue.disabled)
        self.assertEqual(view.repeat.style, IBIO.discord.ButtonStyle.success)

    async def test_follow_queue(self):
        board = IBIO.Board()
        msg = Mock(channel=self.channel, edit=AsyncMock(), jump_url="link")
        self.channel.send = AsyncMock(return_value=msg)
        await board.show(self.p, self.channel)
        await board.show(self.p, self.channel)
        self.channel.send.assert_awaited_once()
        self.p.voice = self.voice
        self.p.current = self.track
        self.p.changed()
        self.p.changed()
        await board.pending
        self.assertEqual(msg.edit.await_count, 2)
        self.assertEqual(msg.edit.await_args.kwargs["embed"].title, "test")

    async def test_queue_pages(self):
        self.p.queue.extend((Track("url", f"Song {n}"), self.send) for n in range(50))
        interaction = Mock(response=AsyncMock())
        with patch("IBIO.access", return_value=(self.p, self.channel)):
            await IBIO.queue_page(interaction, 4)
            kwargs = interaction.response.send_message.await_args.kwargs
            self.assertTrue(kwargs["ephemeral"])
            self.assertIn("Song 49", kwargs["embed"].description)
            self.assertEqual(len(kwargs["view"].children), 1)
            self.p.queue.clear()
            await kwargs["view"].children[0].callback(interaction)
            self.assertIn("нет", interaction.response.edit_message.await_args.kwargs["embed"].description)

    async def test_plain_panel(self):
        self.channel.permissions_for.return_value.embed_links = False
        payload = IBIO.presentation(self.p, self.channel)
        self.assertIsNone(payload["embed"])
        self.assertIn("Добавить", payload["content"])

    async def test_prepared_audio(self):
        import music
        with patch.object(music.OpusStream, "__init__", return_value=None), \
                patch.object(music.OpusStream, "cleanup"), \
                patch.object(music.discord.FFmpegOpusAudio, "read",
                             side_effect=[b"OpusHead", b"OpusTags", b"first", b"second"]):
            source = music.OpusStream()
            source.cleanup = Mock()
            source.prime()
            self.assertEqual(source.read(), b"first")
            self.assertEqual(source.read(), b"second")

    async def test_fresh_stream(self):
        import music
        self.track = Track("url", "song", stream_url="cached", valid_until=music.time.monotonic()+30)
        with patch("music.resolve") as resolve, patch("music.audio") as audio:
            self.voice.play.side_effect = lambda src, after: after(None)
            await self.add()
            await asyncio.wait_for(self.p.task, 2)
            resolve.assert_not_awaited()
            audio.assert_called_once_with("cached")
            audio.return_value.prime.assert_called_once()

    async def test_voice_readiness(self):
        import music
        state = self.voice._connection
        state.dave_protocol_version = 1
        state.can_encrypt = False
        task = asyncio.create_task(music.wait_voice(self.voice))
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        state.can_encrypt = True
        await asyncio.wait_for(task, 1)

    def test_share_links(self):
        song = "0VjIjW4GlUZAMYd2vXMi3b"
        for link in ["spotify:track:" + song, "https://open.spotify.com/intl-ru/track/" + song + "?si=1"]:
            self.assertEqual(normalize(link), "https://song.link/s/" + song)
        for link in ["music.yandex.ru/track/60292250", "https://music.yandex.ru/album/11/track/60292250?x=1"]:
            self.assertEqual(normalize(link), "https://song.link/ya/60292250")
        for link in ["https://open.spotify.com/playlist/" + song, "https://music.yandex.ru/track/1/../../",
                     "https://song.link/s/" + song, "https://open.spotify.com.evil/track/" + song]:
            with self.assertRaises(ValueError):
                normalize(link)

    def test_match(self):
        import music
        entries = [{"title": "Cheel - Blue Dream remix"}, {"title": "Blue Dream", "channel": "Cheel - Topic"}]
        self.assertIs(music.select_recording(entries, "Blue Dream", "Cheel"), entries[1])
        with self.assertRaises(ValueError):
            music.select_recording(entries, "Blue Dream", "Someone Else")

    def test_direct_video(self):
        import music
        with patch("music.yt_dlp.YoutubeDL") as client:
            client.return_value.__enter__.return_value.extract_info.return_value = {
                "id": "abcdefghijk", "title": "Song", "url": "https://a.googlevideo.com/audio"}
            track = music.extract("https://youtu.be/abcdefghijk", False)
            self.assertEqual(client.call_args.args[0]["source_address"], "0.0.0.0")
            self.assertTrue(client.call_args.args[0]["format"].startswith("bestaudio[protocol^=m3u8]/"))
            self.assertTrue(track.stream_url)
            client.return_value.__enter__.return_value.extract_info.side_effect = music.yt_dlp.utils.DownloadError("HTTP 429")
            with self.assertRaisesRegex(music.SourceError, "ограничил"):
                music.extract("https://youtu.be/abcdefghijk", False)

    def test_voice_dependencies(self):
        from importlib.metadata import version
        import davey
        self.assertEqual(version("discord.py"), "2.7.1")
        self.assertEqual(version("davey"), "0.1.7")
        self.assertTrue(hasattr(davey.DaveSession, "ready"))

    async def test_voice_timeout(self):
        import music
        with patch("music.resolve"), patch("music.audio") as audio, \
                patch("music.wait_voice", side_effect=music.VoiceTimeout("Голосовой канал")):
            await self.add()
            await asyncio.wait_for(self.p.task, 2)
            self.voice.play.assert_not_called()
            self.assertIn("Голосовой канал", self.send.await_args.args[0])
            self.assertNotIn("названием", self.send.await_args.args[0])
            audio.return_value.cleanup.assert_called_once()
            self.voice.disconnect.assert_awaited_once()

    async def test_source_card_and_favorites(self):
        import music
        video = "https://www.youtube.com/watch?v=fHI8X4OXluQ"
        self.p.voice = self.voice
        links = [("https://open.spotify.com/track/0VjIjW4GlUZAMYd2vXMi3b", "Spotify"),
                 ("https://music.yandex.ru/album/10198289/track/60292250", "Яндекс Музыка")]
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", IBIO_DB=d+"/test.db"):
            for url, platform in links:
                with patch("music.urlopen") as fetch, patch("music.yt_dlp.YoutubeDL") as client:
                    fetch.return_value.__enter__.return_value.read.return_value = (
                        b'<title>Blinding Lights by The Weeknd</title>'
                        b'<meta property="og:image" content="https://example.com/art"/>')
                    client.return_value.__enter__.return_value.extract_info.side_effect = [
                        {"entries": [{"title": "The Weeknd - Blinding Lights", "id": "fHI8X4OXluQ"}]},
                        {"id": "fHI8X4OXluQ", "title": "YouTube recording", "duration": 198,
                         "thumbnail": "https://example.com/video", "url": "https://a.googlevideo.com/audio"}]
                    track = music.extract(url + "?si=secret", False)
                self.p.current = track
                embed = IBIO.card(self.p)
                self.assertEqual(embed.title, "The Weeknd — Blinding Lights")
                self.assertEqual(embed.url, url)
                self.assertEqual(embed.thumbnail.url, "https://example.com/art")
                self.assertEqual(embed.description, platform + "  ·  3:18")
                self.assertEqual(track.playback_url, video)
                self.assertEqual(track.stream_url, "https://a.googlevideo.com/audio")
                self.assertEqual(favorites(1, track)[0].url, url)
            self.assertEqual(len(favorites(1)), 2)

    async def test_fallback_refresh_uses_playback_url(self):
        original = "https://music.youtube.com/watch?v=abcdefghijk"
        audio_link = "https://soundcloud.com/artist/song"
        self.track = Track(audio_link, "Alternative").with_origin(original, "Original", "")
        self.assertEqual(self.track.platform, "YouTube Music")
        self.assertEqual(self.track.url, original)
        with patch("music.resolve", return_value="fresh") as resolve, patch("music.audio"):
            self.voice.play.side_effect = lambda src, after: after(None)
            await self.add()
            await asyncio.wait_for(self.p.task, 2)
            resolve.assert_awaited_once_with(audio_link, True)
