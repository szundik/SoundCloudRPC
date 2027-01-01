"""Verify the signed release and mandatory permissions for the next version."""

import hashlib
import json
from pathlib import Path
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "firefox-extension"


class SignedAddonTests(unittest.TestCase):
    def test_signed_bundle_and_required_permissions(self):
        path = ADDON / "soundcloud-rpc-bridge-1.0.8-signed.xpi"
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         "50161f30d6a9c1b6d5d2393cc548c683cebbb4cb7aba8d9d118f8207e0e676fe")
        with zipfile.ZipFile(path) as archive:
            self.assertIn("META-INF/mozilla.rsa", archive.namelist())
            signed_manifest = json.loads(archive.read("manifest.json"))
            source_manifest = json.loads((ADDON / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(signed_manifest["version"], "1.0.8")
            self.assertEqual(signed_manifest, source_manifest)
            for filename in ("content.js", "level_meter.js"):
                self.assertEqual(archive.read(filename).replace(b"\r\n", b"\n"),
                                 (ADDON / filename).read_bytes().replace(b"\r\n", b"\n"))
            self.assertEqual(source_manifest["version"], "1.0.8")
            for manifest in (signed_manifest, source_manifest):
                permissions = manifest["browser_specific_settings"]["gecko"]["data_collection_permissions"]
                self.assertIn("websiteContent", permissions["required"])
                self.assertEqual(permissions["optional"], [])
                self.assertIn("https://soundcloud.com/*", manifest["host_permissions"])
                self.assertIn("http://127.0.0.1:8765/*", manifest["host_permissions"])
                self.assertEqual(manifest.get("optional_host_permissions", []), [])


if __name__ == "__main__":
    unittest.main()
