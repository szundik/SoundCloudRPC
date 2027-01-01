"""Settings survive invalid files and interrupted replacement."""

import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import lyrics


class SettingsRecoveryTests(unittest.TestCase):
    def test_startup_error_reflects_remaining_shortcut(self):
        window = lyrics.LyricsWindow.__new__(lyrics.LyricsWindow)
        window.startup_setting = MagicMock()
        window.startup_setting.get.return_value = False
        window.status = MagicMock()
        with patch.object(lyrics, "set_startup_shortcut", side_effect=OSError("locked")), \
             patch.object(lyrics, "startup_shortcut_exists", return_value=True):
            window._toggle_startup()
        window.startup_setting.set.assert_called_once_with(True)
        window.status.config.assert_called_once()

    def test_windows_installer_uses_the_canonical_startup_names(self):
        installer = (Path(lyrics.__file__).resolve().parent / "installer" / "SoundCloudRPC.iss").read_text(encoding="utf-8")
        self.assertIn('Name: "{userstartup}\\SoundCloudRPC";', installer)
        self.assertIn('Name: "{userstartup}\\SoundCloudLyrics";', installer)

    def test_startup_indicator_uses_actual_shortcut(self):
        variable = "XDG_CONFIG_HOME" if sys.platform.startswith("linux") else "APPDATA"
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(os.environ, {variable: directory}):
            path = lyrics._startup_shortcut_path()
            self.assertFalse(lyrics.startup_shortcut_exists())
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("example", encoding="utf-8")
            self.assertTrue(lyrics.startup_shortcut_exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows APPDATA behavior")
    def test_missing_appdata_does_not_target_a_relative_path(self):
        with patch.dict(os.environ, {"APPDATA": ""}):
            self.assertFalse(lyrics.startup_shortcut_exists())
            with self.assertRaises(OSError):
                lyrics.set_startup_shortcut(True)

    @unittest.skipUnless(sys.platform == "win32", "Windows shortcut compatibility")
    def test_legacy_and_current_startup_names_are_handled(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(os.environ, {"APPDATA": directory}):
            primary, legacy = lyrics._startup_shortcut_paths()
            primary.parent.mkdir(parents=True, exist_ok=True)
            legacy.write_text("old shortcut", encoding="utf-8")
            self.assertTrue(lyrics.startup_shortcut_exists())
            with patch.object(lyrics.subprocess, "run") as run:
                lyrics.set_startup_shortcut(True)
                encoded = run.call_args.args[0][-1]
                script = base64.b64decode(encoded).decode("utf-16le")
                self.assertIn(str(legacy), script)
            primary.write_text("new shortcut", encoding="utf-8")
            unrelated = primary.with_name("other.lnk")
            unrelated.write_text("keep", encoding="utf-8")
            lyrics.set_startup_shortcut(False)
            self.assertFalse(primary.exists())
            self.assertFalse(legacy.exists())
            self.assertTrue(unrelated.exists())
            self.assertFalse(lyrics.startup_shortcut_exists())

    def test_invalid_files_and_invalid_values_use_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with patch.object(lyrics, "_settings_path", return_value=path):
                for content in ('null', '[]', '{invalid'):
                    with self.subTest(content=content):
                        path.write_text(content, encoding="utf-8")
                        self.assertEqual(lyrics.load_settings(), lyrics._SETTINGS_DEFAULTS)
                path.write_text(json.dumps({"wave_animation": "false", "keep_open": False}), encoding="utf-8")
                loaded = lyrics.load_settings()
                self.assertIs(loaded["wave_animation"], True)
                self.assertIs(loaded["keep_open"], False)

    def test_failed_replace_preserves_previous_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            original = {"keep_open": False}
            path.write_text(json.dumps(original), encoding="utf-8")
            with patch.object(lyrics, "_settings_path", return_value=path):
                with patch.object(lyrics.os, "replace", side_effect=OSError("disk error")):
                    with self.assertRaises(OSError):
                        lyrics.save_settings({"keep_open": True})
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), original)
                self.assertEqual(list(path.parent.glob(".settings-*.tmp")), [])
                lyrics.save_settings({"keep_open": True})
                self.assertIs(lyrics.load_settings()["keep_open"], True)


if __name__ == "__main__":
    unittest.main()
