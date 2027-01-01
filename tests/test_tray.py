"""Tray readiness and playback visibility checks."""

import threading
import unittest
from unittest.mock import MagicMock, patch

from models import Song
import tray


class TrayTests(unittest.TestCase):
    def test_optional_tray_visibility_covers_idle_and_paused_tracks(self):
        stop = threading.Event()
        icon = MagicMock()
        on_click = MagicMock()

        def run(setup):
            setup(icon)
            stop.wait(3)

        icon.run.side_effect = run
        with patch.object(tray.pystray, "Icon", return_value=icon):
            tray_icon = tray.SoundCloudTray(on_click)
            try:
                tray_icon.update(None, always_visible=True)
                self.assertTrue(icon.visible)
                self.assertIn("Várakozás", icon.title)
                tray_icon._handle_click(icon, None)
                on_click.assert_not_called()

                paused = Song("Song", "Artist", "Album", False)
                tray_icon.update(paused, always_visible=True)
                self.assertTrue(icon.visible)
                tray_icon._handle_click(icon, None)
                on_click.assert_called_once_with(paused)
                tray_icon.update(paused, always_visible=False)
                self.assertFalse(icon.visible)
            finally:
                stop.set()
                tray_icon._thread.join(3)

    def test_exit_requests_shutdown_and_stops_icon(self):
        stopped = threading.Event()
        exit_requested = threading.Event()
        icon = MagicMock()
        def run(setup):
            setup(icon)
            stopped.wait(3)
        icon.run.side_effect = run
        icon.stop.side_effect = stopped.set
        with patch.object(tray.pystray, "Icon", return_value=icon):
            tray_icon = tray.SoundCloudTray(lambda song: None, on_exit=exit_requested.set)
            tray_icon._handle_exit(icon, None)
            tray_icon._thread.join(3)
        self.assertTrue(exit_requested.is_set())
        icon.stop.assert_called_once()
        self.assertFalse(tray_icon._thread.is_alive())

    def test_menu_refreshes_when_song_availability_changes(self):
        stop = threading.Event()
        icon = MagicMock()
        icon.run.side_effect = lambda setup: (setup(icon), stop.wait(3))
        with patch.object(tray.pystray, "Icon", return_value=icon):
            tray_icon = tray.SoundCloudTray(lambda song: None)
            try:
                tray_icon.update(None, always_visible=True)
                self.assertEqual(icon.update_menu.call_count, 1)
                song = Song("Song", "Artist", "Album", True)
                tray_icon.update(song, always_visible=True)
                self.assertEqual(icon.update_menu.call_count, 2)
                tray_icon.update(song, always_visible=True)
                self.assertEqual(icon.update_menu.call_count, 2)
                tray_icon.update(None, always_visible=True)
                self.assertEqual(icon.update_menu.call_count, 3)
            finally:
                stop.set()
                tray_icon._thread.join(3)

    def test_icon_is_used_only_after_setup(self):
        stop = threading.Event()
        icon = MagicMock()

        def run(setup):
            setup(icon)
            stop.wait(3)

        icon.run.side_effect = run
        with patch.object(tray.pystray, "Icon", return_value=icon):
            tray_icon = tray.SoundCloudTray(lambda song: None)
            try:
                self.assertTrue(tray_icon._available)
                tray_icon.update(Song("Song", "Artist", "Album", True))
                self.assertTrue(icon.visible)
                tray_icon.hide()
                self.assertFalse(icon.visible)
            finally:
                stop.set()
                tray_icon._thread.join(3)
            self.assertFalse(tray_icon._available)


if __name__ == "__main__":
    unittest.main()
