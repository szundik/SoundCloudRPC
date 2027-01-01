"""Ensure the bundled signed add-on matches the source used by the app."""

import hashlib
import json
from pathlib import Path
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "firefox-extension"


class SignedAddonTests(unittest.TestCase):
    def test_signed_bundle_matches_source(self):
        path = ADDON / "soundcloud-rpc-bridge-1.0.7-signed.xpi"
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         "0e4b8231a4dc424f5f6621f2f8db491bf9b8816a245fd4227d036dfd8b820643")
        with zipfile.ZipFile(path) as archive:
            self.assertIn("META-INF/mozilla.rsa", archive.namelist())
            signed_manifest = json.loads(archive.read("manifest.json"))
            source_manifest = json.loads((ADDON / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(signed_manifest, source_manifest)
            for name in ("content.js", "level_meter.js"):
                signed = archive.read(name).replace(b"\r\n", b"\n")
                source = (ADDON / name).read_bytes().replace(b"\r\n", b"\n")
                self.assertEqual(signed, source)


if __name__ == "__main__":
    unittest.main()
