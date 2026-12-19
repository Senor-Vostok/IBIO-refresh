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
            await asyncio.sleep(0)
            with self.assertRaises(ValueError):
                await self.p.enqueue(Mock(), self.track, self.send)
            await self.p.clear()
            self.assertIsNone(self.p.current)
            self.assertIsNone(self.p.voice)
            self.assertFalse(self.p.queue)
