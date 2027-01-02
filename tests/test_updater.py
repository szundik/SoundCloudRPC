import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
import updater


def release(tag="v0.2.2", data=b"installer"):
    base = "https://github.com/szundik/SoundCloudRPC/releases"
    return {
        "tag_name": tag, "draft": False, "prerelease": False,
        "html_url": f"{base}/tag/{tag}",
        "assets": [{"name": updater.INSTALLER_NAME,
                    "browser_download_url": f"{base}/download/{tag}/{updater.INSTALLER_NAME}",
                    "digest": "sha256:" + hashlib.sha256(data).hexdigest()}],
    }


class UpdaterTests(unittest.TestCase):
    def test_installer_and_application_versions_match(self):
        installer = (Path(__file__).resolve().parents[1] / "installer" / "SoundCloudRPC.iss").read_text(encoding="utf-8")
        self.assertIn(f'#define AppVersion "{updater.APP_VERSION}"', installer)

    def test_stable_release_and_unsafe_assets(self):
        response = Mock(status_code=200)
        session = Mock()
        session.get.return_value = response
        response.json.return_value = release()
        found = updater.check_for_update(session)
        self.assertEqual(found["version"], "v0.2.2")
        self.assertIsNotNone(found["installer"])
        response.json.return_value = release("v0.2.1")
        self.assertIsNone(updater.check_for_update(session))
        response.json.return_value = release("v0.2.2-rc1")
        with self.assertRaises(ValueError):
            updater.check_for_update(session)
        metadata = release()
        metadata["assets"][0]["browser_download_url"] = "https://example.com/installer.exe"
        response.json.return_value = metadata
        self.assertIsNone(updater.check_for_update(session)["installer"])
        response.status_code = 404
        self.assertIsNone(updater.check_for_update(session))

    def test_download_verifies_digest_and_redirect_host(self):
        payload = b"verified installer"
        metadata = release(data=payload)
        response = Mock(status_code=200)
        session = Mock()
        session.get.return_value = response
        response.json.return_value = metadata
        update = updater.check_for_update(session)
        download = Mock()
        download.url = "https://release-assets.githubusercontent.com/file"
        download.iter_content.return_value = [payload]
        session.get.return_value.__enter__ = Mock(return_value=download)
        session.get.return_value.__exit__ = Mock(return_value=False)
        with tempfile.TemporaryDirectory() as folder:
            destination = str(Path(folder) / "verified")
            Path(destination).mkdir()
            real_mkdtemp = tempfile.mkdtemp
            def choose_dir(*args, **kwargs):
                if kwargs.get("prefix") == "soundcloud-rpc-update-":
                    return destination
                return real_mkdtemp(*args, **kwargs)
            with patch.object(updater.tempfile, "mkdtemp", side_effect=choose_dir):
                path = updater.download_installer(update["installer"], session)
            self.assertEqual(path.read_bytes(), payload)
        download.url = "https://example.com/file"
        with self.assertRaises(ValueError):
            updater.download_installer(update["installer"], session)
        download.url = "https://release-assets.githubusercontent.com/file"
        download.iter_content.return_value = [b"tampered"]
        with self.assertRaises(ValueError):
            updater.download_installer(update["installer"], session)

    def test_network_failure_is_not_reported_as_up_to_date(self):
        session = Mock()
        session.get.side_effect = requests.Timeout()
        with self.assertRaises(requests.Timeout):
            updater.check_for_update(session)
