"""Regression checks for playback state and lyrics caching."""

import tempfile
import json
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import bridge_server
import lyrics
from main import should_refresh_presence


class BridgeTests(unittest.TestCase):
    def test_invalid_times_do_not_reach_playback(self):
        client = bridge_server.app.test_client()
        for value in ("NaN", "Infinity", -2, None):
            response = client.post("/now-playing", json={
                "source": "soundcloud", "title": "Test", "position": value,
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(client.get("/now-playing").json["position"], 0)

    def test_wrong_source_is_rejected(self):
        client = bridge_server.app.test_client()
        response = client.post("/now-playing", json={"source": "other", "title": "Test"})
        self.assertEqual(response.status_code, 403)


class LyricsCacheTests(unittest.TestCase):
    def test_damaged_entries_do_not_block_valid_lyrics_or_future_saves(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cache.json"
            def key(title):
                return lyrics._lyrics_cache_key("Artist", title)
            entries = {
                key("Good"): {"status": "ready", "updated": "bad", "result": {"plain": "Example"}},
                key("Broken pending"): {"status": "pending", "updated": "not a timestamp"},
                key("NaN pending"): {"status": "pending", "updated": "NaN"},
                key("Future pending"): {"status": "pending", "updated": time.time() + 86400},
                key("Broken miss"): {"status": "ready", "updated": None, "result": None},
                key("Broken result"): {"status": "ready", "updated": time.time(), "result": ["not a lyric result"]},
                key("Broken text"): {"status": "ready", "updated": time.time(), "result": {"synced": 5}},
            }
            path.write_text(json.dumps(entries), encoding="utf-8")
            with patch.object(lyrics, "_lyrics_cache_path", return_value=path):
                self.assertEqual(lyrics.load_lyrics_cache("Artist", "Good"), (True, {"plain": "Example"}))
                for title in ("Broken pending", "NaN pending", "Future pending", "Broken miss", "Broken result", "Broken text"):
                    self.assertEqual(lyrics.load_lyrics_cache("Artist", title), (False, None))
                self.assertTrue(lyrics.mark_lyrics_cache_pending("Artist", "Broken pending"))
                lyrics.save_lyrics_cache("Artist", "New", {"plain": "New example"})
                self.assertEqual(lyrics.load_lyrics_cache("Artist", "Good"), (True, {"plain": "Example"}))
                self.assertEqual(lyrics.load_lyrics_cache("Artist", "New"), (True, {"plain": "New example"}))

    def test_service_errors_are_not_treated_as_missing_lyrics(self):
        for status, unavailable in ((404, False), (403, True)):
            lyrics._LRCLIB_STATE.unavailable = False
            response = Mock(status_code=status)
            with patch.object(lyrics.requests, "get", return_value=response):
                self.assertIsNone(lyrics._lrclib_get("https://example.invalid", {}, False))
            self.assertEqual(lyrics._LRCLIB_STATE.unavailable, unavailable)

    def test_completed_lyrics_survive_failed_or_duplicate_requests(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(lyrics, "_lyrics_cache_path", return_value=Path(folder) / "cache.json"):
                self.assertTrue(lyrics.mark_lyrics_cache_pending("Artist", "Song"))
                self.assertFalse(lyrics.mark_lyrics_cache_pending("Artist", "Song"))
                result = {"plain": "Example"}
                lyrics.save_lyrics_cache("Artist", "Song", result)
                lyrics.save_lyrics_cache("Artist", "Song", None)
                lyrics.clear_pending_lyrics_cache("Artist", "Song")
                self.assertEqual(lyrics.load_lyrics_cache("Artist", "Song"), (True, result))

    def test_failed_pending_request_can_be_retried(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(lyrics, "_lyrics_cache_path", return_value=Path(folder) / "cache.json"):
                lyrics.mark_lyrics_cache_pending("Artist", "Song")
                lyrics.clear_pending_lyrics_cache("Artist", "Song")
                self.assertEqual(lyrics.load_lyrics_cache("Artist", "Song"), (False, None))


class PlaybackTests(unittest.TestCase):
    def test_audio_levels_are_bounded_and_invalid_values_ignored(self):
        from bridge_server import _audio_levels, app
        self.assertEqual(_audio_levels([-1, 2] + [0.5] * 10), [0.0, 1.0] + [0.5] * 10)
        self.assertIsNone(_audio_levels([float("nan")] * 12))
        self.assertIsNone(_audio_levels([True] * 12))
        self.assertIsNone(_audio_levels([0.5] * 13))
        with app.test_client() as client:
            data = {"source": "soundcloud", "title": "Test", "artist": "Artist",
                    "audio_levels": [0.3] * 12}
            self.assertEqual(client.post("/now-playing", json=data).status_code, 200)
            self.assertEqual(client.get("/now-playing").get_json()["audio_levels"], [0.3] * 12)
            data["audio_state"] = "silent_stream"
            client.post("/now-playing", json=data)
            self.assertEqual(client.get("/now-playing").get_json()["audio_state"], "silent_stream")
            data["audio_state"] = "unexpected user data"
            client.post("/now-playing", json=data)
            self.assertNotIn("audio_state", client.get("/now-playing").get_json())
            data["audio_levels"] = ["bad"] * 12
            client.post("/now-playing", json=data)
            self.assertNotIn("audio_levels", client.get("/now-playing").get_json())

    def test_fullscreen_focus_changes_at_the_timestamp(self):
        window = object.__new__(lyrics.LyricsWindow)
        window.lyric_times = [10, 20, 30]
        lead = lyrics.SYNC_LEAD_SECONDS
        self.assertEqual(window._lyric_focus(19.9 - lead), 0)
        self.assertEqual(window._lyric_focus(20 - lead), 1)

    def test_discord_refresh_respects_retry_and_heartbeat(self):
        state = ("Song", "Artist", True, "Album")
        self.assertTrue(should_refresh_presence(state, None, 1, 0, 0))
        self.assertFalse(should_refresh_presence(state, state, 20, 1, 0))
        self.assertTrue(should_refresh_presence(state, state, 31, 1, 0))
        self.assertFalse(should_refresh_presence(state, None, 5, 0, 10))
        self.assertTrue(should_refresh_presence(state, None, 10, 0, 10))


if __name__ == "__main__":
    unittest.main()
