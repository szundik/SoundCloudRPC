"""Exercise track transitions in a real, hidden Tk window."""

import time
import threading
import tkinter as tk
import unittest
from unittest.mock import MagicMock, patch

import bridge_server
import lyrics
from werkzeug.serving import make_server


class LyricsWindowTests(unittest.TestCase):
    def test_fullscreen_progress_reuses_visible_wave_items(self):
        root = tk.Tk()
        root.withdraw()
        original_toplevel = tk.Toplevel

        def hidden_toplevel(parent):
            window = original_toplevel(parent)
            window.withdraw()
            window.focus_force = lambda: None
            return window

        owner = MagicMock()
        owner.tk = tk
        owner.root = root
        owner.title = "Example track"
        owner.artist = "Example artist"
        owner.artwork = None
        owner.colors = {"accent": "#ff7849"}
        owner.fullscreen_topmost.get.return_value = False
        owner.animations_enabled.get.return_value = True
        owner.wave_animation.get.return_value = True
        view = None
        try:
            with patch.object(tk, "Toplevel", side_effect=hidden_toplevel):
                view = lyrics.FullscreenLyricsView(owner)
            owner.fullscreen_view = view
            items = view.canvas.find_all()
            heading = view.canvas.bbox(items[1])
            mark = view.canvas.bbox(*items[2:12])
            self.assertLessEqual(abs((heading[1] + heading[3]) - (mark[1] + mark[3])), 4)
            view.update_track(owner.title, owner.artist, None, 1, 100, 99,
                              0.01, True, owner.colors, [], 0)
            original_items = tuple(view.wave_items)
            view.update_track(owner.title, owner.artist, None, 12, 100, 88,
                              0.12, True, owner.colors, [], 0)
            self.assertEqual(tuple(view.wave_items), original_items)
            self.assertEqual(view.canvas.itemcget("wave_elapsed", "text"), "00:12")
            self.assertEqual(view.canvas.itemcget("wave_remaining", "text"), "−01:28")
        finally:
            if view is not None:
                view.close()
            root.destroy()

    def test_empty_track_followed_by_timed_lyrics(self):
        original_tk = tk.Tk
        real_get_current_song = lyrics.get_current_song

        def hidden_root(*args, **kwargs):
            root = original_tk(*args, **kwargs)
            root.withdraw()
            return root

        def cached(_artist, title, wait_seconds=0):
            if title == "Empty":
                return True, None
            return True, {"synced": "[00:01.00]First line\n[00:03.00]Second line"}

        with patch.object(tk, "Tk", side_effect=hidden_root), \
             patch.object(lyrics, "load_settings", return_value=dict(lyrics._SETTINGS_DEFAULTS)), \
             patch.object(lyrics, "get_current_song", return_value=None), \
             patch.object(lyrics, "load_artwork_cache", return_value=None), \
             patch.object(lyrics, "load_lyrics_cache", side_effect=cached), \
             patch.object(lyrics, "set_soundcloud_window_icon"):
            window = lyrics.LyricsWindow("Artist", "Empty")
            try:
                mark = next(mark for mark, variable in window.setting_rows
                            if variable is window.tray_always_visible)
                self.assertEqual(str(mark.cget("takefocus")), "1")
                self.assertTrue(mark.bind("<space>"))
                self.assertTrue(mark.bind("<Return>"))
                with patch.object(lyrics, "save_settings") as save:
                    window.tray_always_visible.set(True)
                    window._persist_settings()
                    self.assertIs(save.call_args.args[0]["tray_always_visible"], True)
                    window.notifications_enabled.set(False)
                    window._persist_settings()
                    self.assertIs(save.call_args.args[0]["notifications"], False)

                def wait_for_mode(mode):
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        window.root.update()
                        if window.mode == mode:
                            return
                        time.sleep(0.01)
                    self.fail(f"Expected {mode}, got {window.mode}")

                wait_for_mode("empty")
                window._update_player_state({
                    "title": "Timed", "artist": "Artist", "position": 2,
                    "duration": 5, "playing": True,
                })
                wait_for_mode("synced")
                self.assertEqual(window.lyric_lines, ["First line", "Second line"])
                window._update_player_state({
                    "title": "Timed", "artist": "Artist", "position": 3,
                    "duration": 5, "playing": True,
                })
                self.assertEqual(window.last_line, 1)
                # Exercise a separate loopback bridge; never touch the user's live port.
                server = make_server("127.0.0.1", 0, bridge_server.app)
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                self.addCleanup(worker.join, 2)
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                url = f"http://127.0.0.1:{server.server_port}/now-playing"
                levels = [i / 12 for i in range(12)]
                sent = lyrics.requests.post(url, json={
                    "source": "soundcloud", "title": "Timed", "artist": "Artist",
                    "position": 3, "duration": 5, "playing": True, "audio_levels": levels,
                }, timeout=2)
                self.assertEqual(sent.status_code, 200)
                with patch.object(lyrics, "BRIDGE_URL", url):
                    snapshot = real_get_current_song()
                view = MagicMock()
                window.fullscreen_view = view
                window._update_player_state(snapshot)
                self.assertEqual(view.update_track.call_args.args[-1], levels)
                window._update_player_state(None)
                self.assertFalse(window.is_playing)
                self.assertIn("VÁRAKOZÁS", window.status.cget("text"))
                view.playback_unavailable.assert_called_once()
                window.fullscreen_view = None
                window._update_player_state({
                    "title": "Timed", "artist": "Artist", "position": 3,
                    "duration": 5, "playing": True,
                })
                self.assertTrue(window.is_playing)
                self.assertIn("LEJÁTSZÁS", window.status.cget("text"))
                # Disabling animation mid-transition restores readable colors.
                window._set_track_header()
                window.animations_enabled.set(False)
                with patch.object(window, "_persist_settings"):
                    window._toggle_animations()
                self.assertIsNone(window.header_animation_job)
                self.assertEqual(window.title_label.cget("fg"), window.colors["foreground"])
            finally:
                window._close()


if __name__ == "__main__":
    unittest.main()
