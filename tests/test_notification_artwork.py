"""Notification timing and rapid-track-change regression checks."""
import unittest
import asyncio
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch

import main
import media
from PIL import Image
from models import Song


class NotificationArtworkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        settings = patch.object(main, "load_settings", return_value={"notifications": True})
        settings.start()
        self.addCleanup(settings.stop)

    async def test_real_background_cover_download_reaches_notification(self):
        song = Song("Title", "Artist", "SoundCloud", True)
        snapshot = {"title": "Title", "artist": "Artist", "playing": True, "artwork": "https://example.test/cover.jpg"}
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(media, "CACHE_DIR", Path(folder)), \
             patch.object(media, "_last_cover_url", None), \
             patch.object(media, "_last_cover_path", None), \
             patch.object(media, "_last_cover_attempt", 0.0), \
             patch.object(media, "_cover_task", None), \
             patch.object(media, "get_current_song_data", return_value=snapshot), \
             patch.object(media, "fetch_best_cover", return_value=Image.new("RGB", (8, 8), "red")), \
             patch.object(main, "get_current_song_data", return_value=snapshot), \
             patch.object(main, "NOTIFICATION_ARTWORK_POLL_SECONDS", 0.01), \
             patch.object(main, "notify") as notify:
            await asyncio.wait_for(main.send_notification(song), timeout=3)
            notified_song = notify.call_args.args[0]
            self.assertEqual(notified_song.id(), song.id())
            self.assertTrue(notified_song.cover_path.is_file())

    async def test_waits_for_matching_artwork(self):
        first = Song("Title", "Artist", "SoundCloud", True)
        ready = Song("Title", "Artist", "SoundCloud", True, Path("cover.jpg"))
        snapshot = {"title": "Title", "artist": "Artist", "artwork": "https://example.test/cover.jpg"}
        with patch.object(main, "get_current_song_data", return_value=snapshot), \
             patch.object(main, "get_current_song", new=AsyncMock(side_effect=[first, ready])), \
             patch.object(main, "NOTIFICATION_ARTWORK_POLL_SECONDS", 0), \
             patch.object(main, "notify") as notify:
            await main.send_notification(first)
            notify.assert_called_once_with(ready)

    async def test_old_track_is_not_notified_after_track_change(self):
        original = Song("Old", "Artist", "SoundCloud", True)
        snapshot = {"title": "New", "artist": "Artist", "artwork": "https://example.test/cover.jpg"}
        with patch.object(main, "get_current_song_data", return_value=snapshot), \
             patch.object(main, "notify") as notify:
            await main.send_notification(original)
            notify.assert_not_called()

    async def test_no_artwork_sends_without_wait(self):
        song = Song("Title", "Artist", "SoundCloud", True)
        snapshot = {"title": "Title", "artist": "Artist", "artwork": ""}
        with patch.object(main, "get_current_song_data", return_value=snapshot), \
             patch.object(main, "get_current_song", new=AsyncMock()) as poll, \
             patch.object(main, "notify") as notify:
            await main.send_notification(song)
            poll.assert_not_awaited()
            notify.assert_called_once_with(song)

    async def test_timeout_keeps_notification_without_image(self):
        song = Song("Title", "Artist", "SoundCloud", True)
        snapshot = {"title": "Title", "artist": "Artist", "artwork": "https://example.test/cover.jpg"}
        with patch.object(main, "get_current_song_data", return_value=snapshot), \
             patch.object(main, "get_current_song", new=AsyncMock(return_value=song)), \
             patch.object(main, "NOTIFICATION_ARTWORK_WAIT_SECONDS", 0), \
             patch.object(main, "notify") as notify:
            await main.send_notification(song)
            notify.assert_called_once_with(song)

    async def test_disabling_notifications_cancels_pending_delivery(self):
        song = Song("Title", "Artist", "SoundCloud", True)
        ready = Song("Title", "Artist", "SoundCloud", True, Path("cover.jpg"))
        snapshot = {"title": "Title", "artist": "Artist", "artwork": "https://example.test/cover.jpg"}
        with patch.object(main, "get_current_song_data", return_value=snapshot), \
             patch.object(main, "get_current_song", new=AsyncMock(return_value=ready)), \
             patch.object(main, "load_settings", return_value={"notifications": False}), \
             patch.object(main, "notify") as notify:
            await main.send_notification(song)
            notify.assert_not_called()
