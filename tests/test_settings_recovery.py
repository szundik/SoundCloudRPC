"""Settings survive invalid files and interrupted replacement."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import lyrics


class SettingsRecoveryTests(unittest.TestCase):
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
