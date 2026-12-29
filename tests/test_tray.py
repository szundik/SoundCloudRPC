"""Tray readiness and playback visibility checks."""

import threading
import unittest
from unittest.mock import MagicMock, patch

from models import Song
import tray


class TrayTests(unittest.TestCase):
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
