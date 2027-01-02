"""Check official stable releases and verify Windows installer downloads."""

import hashlib
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import requests

APP_VERSION = "0.2.1"
RELEASES_URL = "https://api.github.com/repos/szundik/SoundCloudRPC/releases/latest"
RELEASE_PAGE = "https://github.com/szundik/SoundCloudRPC/releases/latest"
INSTALLER_NAME = "SoundCloudRPC-Windows-Setup.exe"
MAX_INSTALLER_BYTES = 150 * 1024 * 1024
VERSION_PATTERN = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")


def version_tuple(value):
    match = VERSION_PATTERN.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, match.groups())) if match else None


def check_for_update(session=requests):
    response = session.get(RELEASES_URL, timeout=(5, 10), headers={"Accept": "application/vnd.github+json"})
    if response.status_code == 404:
        return None  # The repository does not yet have a stable release.
    response.raise_for_status()
    release = response.json()
    version = version_tuple(release.get("tag_name"))
    if release.get("draft") or release.get("prerelease") or version is None:
        raise ValueError("Invalid stable release metadata")
    if version <= version_tuple(APP_VERSION):
        return None
    tag = release["tag_name"]
    expected_page = f"https://github.com/szundik/SoundCloudRPC/releases/tag/{tag}"
    if release.get("html_url") != expected_page:
        raise ValueError("Unexpected release page")
    assets = [asset for asset in release.get("assets", []) if asset.get("name") == INSTALLER_NAME]
    installer = None
    if len(assets) == 1:
        asset = assets[0]
        expected_url = f"https://github.com/szundik/SoundCloudRPC/releases/download/{tag}/{INSTALLER_NAME}"
        digest = asset.get("digest") or ""
        if asset.get("browser_download_url") == expected_url and re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            installer = {"url": expected_url, "sha256": digest[7:]}
    return {"version": tag, "page": expected_page, "installer": installer}


def download_installer(installer, session=requests):
    """Download to a fresh directory, enforce a size limit and check GitHub's digest."""
    with session.get(installer["url"], timeout=(5, 30), stream=True) as response:
        response.raise_for_status()
        target = urlparse(response.url)
        if target.scheme != "https" or target.hostname not in {
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"
        }:
            raise ValueError("Unexpected download host")
        with tempfile.TemporaryDirectory(prefix="soundcloud-rpc-download-") as temporary:
            path = Path(temporary) / INSTALLER_NAME
            total = 0
            digest = hashlib.sha256()
            with path.open("wb") as output:
                for chunk in response.iter_content(chunk_size=65536):
                    total += len(chunk)
                    if total > MAX_INSTALLER_BYTES:
                        raise ValueError("Installer too large")
                    digest.update(chunk)
                    output.write(chunk)
            if not total or digest.hexdigest() != installer["sha256"]:
                raise ValueError("Installer integrity check failed")
            # Move only our verified download to a new directory for the installer.
            destination = Path(tempfile.mkdtemp(prefix="soundcloud-rpc-update-")) / INSTALLER_NAME
            path.replace(destination)
            return destination
