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
        path = ADDON / "soundcloud-rpc-bridge-1.0.9-signed.xpi"
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         "c1e63cab4afddfa04a1d98bed8979f124239892bc8ea95d39c92439f7c453a9c")
        with zipfile.ZipFile(path) as archive:
            self.assertIn("META-INF/mozilla.rsa", archive.namelist())
            signed_manifest = json.loads(archive.read("manifest.json"))
            source_manifest = json.loads((ADDON / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(signed_manifest["version"], "1.0.9")
            self.assertEqual(signed_manifest, source_manifest)
            for filename in ("content.js", "page_meter.js", "meter_client.js"):
                self.assertEqual(archive.read(filename).replace(b"\r\n", b"\n"),
                                 (ADDON / filename).read_bytes().replace(b"\r\n", b"\n"))
            self.assertEqual(source_manifest["version"], "1.0.9")
            for manifest in (signed_manifest, source_manifest):
                permissions = manifest["browser_specific_settings"]["gecko"]["data_collection_permissions"]
                self.assertIn("websiteContent", permissions["required"])
                self.assertEqual(permissions["optional"], [])
                self.assertIn("https://soundcloud.com/*", manifest["host_permissions"])
                self.assertIn("http://127.0.0.1:8765/*", manifest["host_permissions"])
                self.assertEqual(manifest.get("optional_host_permissions", []), [])


if __name__ == "__main__":
    unittest.main()
