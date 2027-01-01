"""Linux-specific checks, run under a virtual X display in CI."""

import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import lyrics
import notifier
from models import Song


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux-specific behavior")
class LinuxTests(unittest.TestCase):
    def test_xdg_paths_and_autostart(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": folder, "XDG_CACHE_HOME": folder}):
                self.assertEqual(lyrics._settings_path(), Path(folder) / "SoundCloudRPC" / "settings.json")
                self.assertEqual(lyrics._lyrics_cache_path(), Path(folder) / "SoundCloudRPC" / "lyrics-cache.json")
                lyrics.set_startup_shortcut(True)
                entry = Path(folder) / "autostart" / "soundcloud-rpc.desktop"
                content = entry.read_text(encoding="utf-8")
                self.assertIn("[Desktop Entry]", content)
                self.assertIn("main.py", content)
                self.assertIn("Terminal=false", content)
                lyrics.set_startup_shortcut(False)
                self.assertFalse(entry.exists())

    def test_media_and_notification_commands(self):
        with patch.object(lyrics.shutil, "which", return_value="/usr/bin/playerctl"), \
             patch.object(lyrics.subprocess, "Popen") as launch:
            self.assertTrue(lyrics.toggle_media_playback())
            self.assertEqual(launch.call_args.args[0], ["/usr/bin/playerctl", "play-pause"])
        with patch.object(notifier.shutil, "which", return_value="/usr/bin/notify-send"), \
             patch.object(notifier.subprocess, "Popen") as launch:
            notifier.notify(Song("Song", "Artist", "Album", True))
            args = launch.call_args.args[0]
            self.assertEqual(args[0], "notify-send")
            self.assertIn("--app-name=SoundCloud RPC", args)
            self.assertIn("Now Playing", args)
            self.assertEqual(Path(args[args.index("--icon") + 1]).name, "soundcloud-rpc.svg")
            with tempfile.TemporaryDirectory() as folder:
                cover = Path(folder) / "cover.jpg"
                cover.write_bytes(b"cover")
                notifier.notify(Song("Song", "Artist", "Album", True, cover))
                args = launch.call_args.args[0]
                self.assertEqual(args[args.index("--icon") + 1], str(cover))

    def test_cache_writes_from_multiple_processes(self):
        with tempfile.TemporaryDirectory() as folder:
            env = os.environ.copy()
            env["XDG_CACHE_HOME"] = folder

            def save(index):
                code = (
                    "import lyrics; "
                    f"lyrics.save_lyrics_cache('Artist', 'Song {index}', {{'plain': 'example'}})"
                )
                subprocess.run([sys.executable, "-c", code], env=env, check=True)

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(save, range(16)))
            with patch.dict(os.environ, {"XDG_CACHE_HOME": folder}):
                for index in range(16):
                    self.assertTrue(lyrics.load_lyrics_cache("Artist", f"Song {index}")[0])


if __name__ == "__main__":
    unittest.main()
