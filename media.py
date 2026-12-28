import asyncio
import os
from pathlib import Path
import sys
import threading
import time
from typing import Optional

from artwork import fetch_best_cover
from bridge_server import get_current_song_data
from models import Song


BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = (
    Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "SoundCloudRPC" / "covers"
    if sys.platform.startswith("linux") else BASE_DIR / "cache"
)
COVER_PATH = CACHE_DIR / "cover.jpg"
_cover_lock = threading.Lock()
_last_cover_url = None
_last_cover_attempt = 0.0
_last_cover_path: Optional[Path] = None
_cover_task: Optional[asyncio.Task] = None


def _download_cover(url: str) -> Optional[Path]:
    global _last_cover_url, _last_cover_attempt, _last_cover_path
    if not url:
        return None

    with _cover_lock:
        now = time.monotonic()
        if url == _last_cover_url:
            if _last_cover_path and _last_cover_path.exists():
                return _last_cover_path
            if now - _last_cover_attempt < 30:
                return None

        _last_cover_url = url
        _last_cover_attempt = now
        _last_cover_path = None
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)

            image = fetch_best_cover(url, timeout=5)
            if image is None:
                return None
            image.save(COVER_PATH, format="JPEG", quality=95, subsampling=0)
            _last_cover_path = COVER_PATH
            return COVER_PATH

        except Exception as error:
            print(f"⚠️ Borítókép letöltési hiba: {error}")
            return None


async def get_current_song() -> Optional[Song]:
    global _cover_task
    data = get_current_song_data(max_age_seconds=10)

    if data is None:
        return None

    title = str(data.get("title", "")).strip()
    artist = str(data.get("artist", "")).strip()
    playing = bool(data.get("playing", False))
    artwork = str(data.get("artwork", "")).strip()

    if not title:
        return None

    # Artwork must not delay track changes or Discord updates while the
    # network is slow. Poll the completed download on subsequent updates.
    if _cover_task is not None and _cover_task.done():
        _cover_task = None
    cover_path = (
        _last_cover_path
        if artwork and artwork == _last_cover_url and _last_cover_path
        and _last_cover_path.exists() else None
    )
    if artwork and cover_path is None and _cover_task is None:
        _cover_task = asyncio.create_task(asyncio.to_thread(_download_cover, artwork))

    return Song(
        title=title,
        artist=artist or "Unknown artist",
        album="SoundCloud",
        playing=playing,
        cover_path=cover_path,
    )
