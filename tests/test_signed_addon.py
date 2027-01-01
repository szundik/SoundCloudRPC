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
        path = ADDON / "soundcloud-rpc-bridge-1.0.7-signed.xpi"
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         "0e4b8231a4dc424f5f6621f2f8db491bf9b8816a245fd4227d036dfd8b820643")
        with zipfile.ZipFile(path) as archive:
            self.assertIn("META-INF/mozilla.rsa", archive.namelist())
            signed_manifest = json.loads(archive.read("manifest.json"))
            source_manifest = json.loads((ADDON / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(signed_manifest["version"], "1.0.7")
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
