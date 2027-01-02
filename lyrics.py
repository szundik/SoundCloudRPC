import re
import difflib
import base64
from bisect import bisect_right
import colorsys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import queue
import shutil
import webbrowser

# PyInstaller windowed builds have no console streams.  Keep startup logging
# harmless when Lyrics.exe is launched without command-line arguments.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name, None) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

if sys.platform == "win32":
    import truststore
    truststore.inject_into_ssl()

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk

from artwork import fetch_best_cover
import updater


BRIDGE_URL = "http://127.0.0.1:8765/now-playing"
LRCLIB_GET_URL = "https://lrclib.net/api/get"
LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"

LINE_DELAY = 0.02
SYNC_LEAD_SECONDS = 1.0
_CACHE_LOCK = threading.Lock()
_NEGATIVE_CACHE_TTL_SECONDS = 3 * 60
_PENDING_CACHE_TTL_SECONDS = 3 * 60
_LRCLIB_STATE = threading.local()
_LYRICS_INSTANCE_MUTEX = None
_SETTINGS_DEFAULTS = {
    "keep_open": True,
    "media_controls": True,
    "launch_at_login": False,
    "floating_transparent": False,
    "animations": True,
    "wave_animation": True,
    "fullscreen_topmost": True,
    "tray_always_visible": False,
    "notifications": True,
    "artwork_colors": True,
    "check_updates": True,
    "claude_version": True,
}


def _lyrics_cache_path():
    if sys.platform.startswith("linux"):
        cache_root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    else:
        cache_root = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()))
    return cache_root / "SoundCloudRPC" / "lyrics-cache.json"


def _settings_path():
    if sys.platform.startswith("linux"):
        config_root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        return config_root / "SoundCloudRPC" / "settings.json"
    return _lyrics_cache_path().with_name("settings.json")


def load_settings():
    try:
        stored = json.loads(_settings_path().read_text(encoding="utf-8"))
        if not isinstance(stored, dict):
            return dict(_SETTINGS_DEFAULTS)
        return {
            key: stored[key] if isinstance(stored.get(key), bool) else default
            for key, default in _SETTINGS_DEFAULTS.items()
        }
    except (OSError, ValueError, TypeError):
        return dict(_SETTINGS_DEFAULTS)


def save_settings(settings):
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".settings-", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(settings, temporary)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _startup_shortcut_path():
    if sys.platform.startswith("linux"):
        config_root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        return config_root / "autostart" / "soundcloud-rpc.desktop"
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise OSError("APPDATA is not available")
    return Path(appdata) / "Microsoft/Windows/Start Menu/Programs/Startup/SoundCloudRPC.lnk"


def _startup_shortcut_paths():
    primary = _startup_shortcut_path()
    if sys.platform.startswith("linux"):
        return (primary,)
    # Older Inno Setup builds used a space in the bridge shortcut name.
    return (primary, primary.with_name("SoundCloud RPC.lnk"))


def startup_shortcut_exists():
    try:
        return any(path.is_file() for path in _startup_shortcut_paths())
    except OSError:
        return False


def set_startup_shortcut(enabled):
    shortcuts = _startup_shortcut_paths()
    shortcut = next((path for path in shortcuts if path.is_file()), shortcuts[0])
    if sys.platform.startswith("linux"):
        if not enabled:
            shortcut.unlink(missing_ok=True)
            return
        if getattr(sys, "frozen", False):
            raise RuntimeError("Linux autostart requires a source installation")
        def desktop_arg(value):
            value = str(value).replace("%", "%%")
            return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace('`', '\\`').replace('$', '\\$') + '"'
        command = " ".join(desktop_arg(item) for item in (
            sys.executable, Path(__file__).resolve().with_name("main.py"),
        ))
        shortcut.parent.mkdir(parents=True, exist_ok=True)
        shortcut.write_text(
            "[Desktop Entry]\nType=Application\nName=SoundCloud RPC\n"
            f"Exec={command}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
        return
    if not enabled:
        for path in shortcuts:
            path.unlink(missing_ok=True)
        return
    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).resolve().parent
        candidates = (
            base_dir / "AppSoundCloud.exe",
            base_dir / "SoundCloud.exe",
            base_dir.parent / "AppSoundCloud" / "AppSoundCloud.exe",
        )
        target = next((path for path in candidates if path.is_file()), None)
        if target is None:
            raise FileNotFoundError("SoundCloud bridge executable not found")
        arguments = ""
        working_dir = str(target.parent)
    else:
        target = Path(sys.executable).with_name("pythonw.exe")
        if not target.exists():
            target = Path(sys.executable)
        arguments = f'"{Path(__file__).resolve().with_name("main.py")}"'
        working_dir = str(Path(__file__).resolve().parent)
    ps = (
        "$w=New-Object -ComObject WScript.Shell;"
        f"$s=$w.CreateShortcut('{str(shortcut).replace(chr(39), chr(39)*2)}');"
        f"$s.TargetPath='{str(target).replace(chr(39), chr(39)*2)}';"
        f"$s.Arguments='{arguments.replace(chr(39), chr(39)*2)}';"
        f"$s.WorkingDirectory='{working_dir.replace(chr(39), chr(39)*2)}';"
        "$s.Save()"
    )
    encoded = base64.b64encode(ps.encode("utf-16le")).decode("ascii")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
        check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _artwork_cache_path(artist, title):
    cache_root = _lyrics_cache_path().parent.parent
    key = _lyrics_cache_key(artist, title)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return cache_root / "SoundCloudRPC" / "artwork-cache" / f"{digest}.cover"


def load_artwork_cache(artist, title):
    path = _artwork_cache_path(artist, title)
    try:
        with Image.open(path) as image:
            return image.convert("RGB").copy()
    except Exception:
        return None


def save_artwork_cache(artist, title, source):
    if source is None:
        return
    try:
        if isinstance(source, Image.Image):
            image_buffer = io.BytesIO()
            source.save(image_buffer, format="PNG")
            content = image_buffer.getvalue()
        else:
            content = Path(source).read_bytes()
        with Image.open(io.BytesIO(content)) as image:
            image.verify()

        path = _artwork_cache_path(artist, title)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(
            f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp",
        )
        temp_path.write_bytes(content)
        temp_path.replace(path)

        cached_files = sorted(
            path.parent.glob("*.cover"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for stale_path in cached_files[40:]:
            try:
                stale_path.unlink()
            except OSError:
                pass
    except (OSError, ValueError):
        pass


def _lyrics_cache_key(artist, title):
    return f"{artist.strip().casefold()}\n{title.strip().casefold()}"


def _read_lyrics_cache():
    try:
        with _lyrics_cache_path().open("r", encoding="utf-8") as cache_file:
            data = json.load(cache_file)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    now = time.time()
    normalized = {}
    for key, entry in data.items():
        if not isinstance(entry, dict) or entry.get("status") not in ("pending", "ready"):
            continue
        result = entry.get("result")
        if entry["status"] == "ready":
            if "result" not in entry:
                continue
            if result is not None:
                if not isinstance(result, dict):
                    continue
                texts = (result.get("plain"), result.get("synced"))
                if any(value is not None and not isinstance(value, str) for value in texts):
                    continue
                if not any(value and value.strip() for value in texts):
                    continue
        try:
            updated = float(entry.get("updated", 0))
        except (TypeError, ValueError, OverflowError):
            updated = 0.0
        if not math.isfinite(updated) or updated < 0 or updated > now + 300:
            updated = 0.0
        # A usable lyric remains valuable even if its timestamp was damaged.
        if updated == 0 and entry["status"] == "ready" and result is not None:
            updated = now
        normalized[key] = {**entry, "updated": updated}
    return normalized


@contextmanager
def _cache_file_lock():
    """Serialize cache updates across the bridge and lyrics processes."""
    path = _lyrics_cache_path().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def mark_lyrics_cache_pending(artist, title):
    with _CACHE_LOCK, _cache_file_lock():
        cache = _read_lyrics_cache()
        key = _lyrics_cache_key(artist, title)
        existing = cache.get(key)
        if isinstance(existing, dict):
            status = existing.get("status")
            if status == "ready" and existing.get("result") is not None:
                return False
            try:
                age = time.time() - float(existing.get("updated", 0))
            except (TypeError, ValueError):
                age = float("inf")
            if (status == "pending" and age < _PENDING_CACHE_TTL_SECONDS) or (
                status == "ready" and age < _NEGATIVE_CACHE_TTL_SECONDS
            ):
                return False
        cache[key] = {
            "artist": artist,
            "title": title,
            "status": "pending",
            "updated": time.time(),
        }
        _write_lyrics_cache(cache)
        return True


def save_lyrics_cache(artist, title, result):
    with _CACHE_LOCK, _cache_file_lock():
        cache = _read_lyrics_cache()
        key = _lyrics_cache_key(artist, title)
        existing = cache.get(key)
        if (result is None and isinstance(existing, dict)
                and existing.get("status") == "ready"
                and existing.get("result") is not None):
            return
        cache[key] = {
            "artist": artist,
            "title": title,
            "status": "ready",
            "result": result,
            "updated": time.time(),
        }
        # Keep the cache small and discard entries older than 30 days.
        cutoff = time.time() - 30 * 24 * 60 * 60
        cache = {
            key: entry for key, entry in cache.items()
            if isinstance(entry, dict) and entry.get("updated", 0) >= cutoff
        }
        cache = dict(sorted(
            cache.items(), key=lambda pair: pair[1].get("updated", 0),
        )[-40:])
        _write_lyrics_cache(cache)


def invalidate_lyrics_cache(artist, title):
    """Remove a cached hit or miss so an explicit retry reaches LRCLIB."""
    with _CACHE_LOCK, _cache_file_lock():
        cache = _read_lyrics_cache()
        if cache.pop(_lyrics_cache_key(artist, title), None) is not None:
            _write_lyrics_cache(cache)


def clear_pending_lyrics_cache(artist, title):
    """Release a failed prefetch without discarding a completed result."""
    with _CACHE_LOCK, _cache_file_lock():
        cache = _read_lyrics_cache()
        key = _lyrics_cache_key(artist, title)
        entry = cache.get(key)
        if isinstance(entry, dict) and entry.get("status") == "pending":
            cache.pop(key)
            _write_lyrics_cache(cache)


def _write_lyrics_cache(cache):
    path = _lyrics_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # The bridge and the lyrics window run in separate processes.
        # A shared temporary filename lets concurrent writes collide.
        temp_path = path.with_name(
            f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp",
        )
        temp_path.write_text(
            json.dumps(cache, ensure_ascii=False),
            encoding="utf-8",
        )
        temp_path.replace(path)
    except OSError as error:
        print(f"Lyrics cache write failed: {error}")


def load_lyrics_cache(artist, title, wait_seconds=0):
    key = _lyrics_cache_key(artist, title)
    deadline = time.monotonic() + max(0, wait_seconds)

    while True:
        entry = _read_lyrics_cache().get(key)
        if isinstance(entry, dict):
            if entry.get("status") == "ready":
                result = entry.get("result")
                if result is not None:
                    return True, result
                if time.time() - entry.get("updated", 0) < _NEGATIVE_CACHE_TTL_SECONDS:
                    return True, None
                return False, None
            if entry.get("status") == "pending":
                if time.time() - entry.get("updated", 0) >= _PENDING_CACHE_TTL_SECONDS:
                    return False, None
            else:
                return False, None
        else:
            return False, None

        if time.monotonic() >= deadline:
            return False, None
        time.sleep(0.2)


def format_timestamp(value):
    try:
        total_seconds = max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        total_seconds = 0
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _lrclib_get(url, params, verbose):
    headers = {"User-Agent": "SoundCloudRPC/1.0.5"}
    for attempt in range(2):
        try:
            response = requests.get(
                url, params=params, headers=headers, timeout=(4, 15),
            )
        except requests.RequestException as error:
            _LRCLIB_STATE.unavailable = True
            if attempt == 0:
                time.sleep(1)
                continue
            if verbose:
                print(f"⚠️ LRCLIB kapcsolat nem elérhető: {error}")
            return None

        if response.status_code == 429:
            if attempt == 0:
                retry_after = response.headers.get("Retry-After", "2")
                try:
                    delay = max(0.0, float(retry_after))
                except (TypeError, ValueError):
                    try:
                        retry_date = parsedate_to_datetime(retry_after)
                        if retry_date.tzinfo is None:
                            retry_date = retry_date.replace(tzinfo=timezone.utc)
                        delay = max(
                            0.0,
                            (retry_date - datetime.now(timezone.utc)).total_seconds(),
                        )
                    except (TypeError, ValueError, OverflowError):
                        delay = 2.0
                time.sleep(delay)
                continue
            if verbose:
                print("⚠️ LRCLIB lekérdezési korlát; később újrapróbálom.")
            _LRCLIB_STATE.unavailable = True
            return None

        if 500 <= response.status_code < 600 and attempt == 0:
            time.sleep(1)
            continue
        if response.status_code >= 500:
            _LRCLIB_STATE.unavailable = True
        if response.status_code != 200:
            if response.status_code != 404:
                # Only a genuine 404 means the song was not found. Other
                # failures must not be cached as a missing lyric.
                _LRCLIB_STATE.unavailable = True
            if verbose and response.status_code != 404:
                print(f"⚠️ LRCLIB HTTP {response.status_code}")
            return None
        return response
    return None


# ---------------------------------------------------------
# SoundCloud kapcsolat
# ---------------------------------------------------------

def get_current_song():
    try:
        response = requests.get(
            BRIDGE_URL,
            timeout=2,
        )

        if response.status_code != 200:
            return None

        return response.json()

    except requests.RequestException:
        return None


# ---------------------------------------------------------
# Cím tisztítása
# ---------------------------------------------------------

REMOVE_PATTERNS = [
    r"\(\s*super\s+slowed(?:\s*\+\s*reverb)?\s*\)",
    r"\(\s*ultra\s+slowed(?:\s*\+\s*reverb)?\s*\)",
    r"\(\s*slowed(?:\s*\+\s*reverb)?\s*\)",
    r"\(\s*speed\s*up\s*\)",
    r"\(\s*sped\s*up\s*\)",
    r"\(\s*nightcore\s*\)",
    r"\(\s*remix\s*\)",
    r"\(\s*reverb\s*\)",
    r"\(\s*edit\s*\)",
    r"\(\s*extended\s*\)",
    r"\(\s*8d\s*\)",
    r"\(\s*instrumental\s*\)",
    r"\[\s*super\s+slowed(?:\s*\+\s*reverb)?\s*\]",
    r"\[\s*ultra\s+slowed(?:\s*\+\s*reverb)?\s*\]",
    r"\[\s*slowed(?:\s*\+\s*reverb)?\s*\]",
    r"\[\s*speed\s*up\s*\]",
    r"\[\s*sped\s*up\s*\]",
    r"\[\s*nightcore\s*\]",
    r"\[\s*remix\s*\]",
    r"\[\s*reverb\s*\]",
    r"\[\s*edit\s*\]",
    r"\[\s*extended\s*\]",
    r"\[\s*8d\s*\]",
]


def clean_title(title):
    cleaned = title

    changed = True

    while changed:
        old = cleaned

        for pattern in REMOVE_PATTERNS:
            cleaned = re.sub(
                pattern,
                "",
                cleaned,
                flags=re.IGNORECASE,
            )

        changed = old != cleaned

    # Olyan szövegek eltávolítása, amelyek külön jelölésként
    # a cím végén szerepelnek.
    cleaned = re.sub(
        r"\s*-\s*(super\s+slowed|ultra\s+slowed|slowed|speed\s*up|sped\s*up|"
        r"nightcore|remix|reverb|edit|extended|8d)\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    cleaned = re.sub(
        r"\s*\|\s*(super\s+slowed|ultra\s+slowed|slowed|speed\s*up|sped\s*up|"
        r"nightcore|remix|reverb|edit|extended|8d)\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    # Többszörös szóközök eltüntetése
    cleaned = re.sub(r"\s+", " ", cleaned)

    # Felesleges elválasztók a végéről
    cleaned = re.sub(r"\s*[-|–—]\s*$", "", cleaned)

    return cleaned.strip()


# ---------------------------------------------------------
# LRCLIB
# ---------------------------------------------------------

def make_result(data):
    if not isinstance(data, dict):
        return None

    plain = data.get("plainLyrics")
    synced = data.get("syncedLyrics")

    if not plain and not synced:
        return None

    return {
        "plain": plain,
        "synced": synced,
        "duration": data.get("duration"),
    }


def get_lyrics_exact(artist, title, verbose=True):
    """
    Első próbálkozás:
    pontos előadó + cím.
    """

    try:
        response = _lrclib_get(
            LRCLIB_GET_URL,
            {
                "artist_name": artist,
                "track_name": title,
            },
            verbose,
        )

        if response is None:
            return None

        return make_result(response.json())

    except Exception as error:
        if verbose:
            print(f"⚠️ LRCLIB exact hiba: {error}")
        return None


def search_lyrics(query, verbose=True):
    """
    LRCLIB keresés kulcsszó alapján.
    """

    try:
        response = _lrclib_get(
            LRCLIB_SEARCH_URL,
            {
                "q": query,
            },
            verbose,
        )

        if response is None:
            return []

        data = response.json()

        if not isinstance(data, list):
            return []

        return data

    except Exception as error:
        if verbose:
            print(f"⚠️ LRCLIB search hiba: {error}")
        return []


def find_from_search(
    results,
    artist,
    title,
):
    """
    Megpróbáljuk megtalálni a legjobb találatot.
    """

    artist_lower = artist.lower().strip()
    title_lower = title.lower().strip()

    def normalize(value):
        return re.sub(r"[^\w]+", " ", str(value).casefold()).strip()

    wanted = normalize(title_lower)
    wanted_artist = normalize(artist_lower)
    ranked = []
    for item in results:
        if not isinstance(item, dict):
            continue
        item_title = str(item.get("trackName", "")).strip()
        item_artist = str(item.get("artistName", "")).strip()
        if not item_title:
            continue
        candidate = normalize(item_title)
        similarity = difflib.SequenceMatcher(None, wanted, candidate).ratio()
        if wanted == candidate:
            score = 100
        elif wanted in candidate or candidate in wanted:
            score = 82 + min(len(wanted), len(candidate)) / max(len(wanted), len(candidate)) * 10
        else:
            score = similarity * 78
        # SoundCloud's uploader is often not the original artist, so artist
        # matching is only a small tie-breaker after title quality.
        if wanted_artist and wanted_artist in normalize(item_artist):
            score += 3
        if item.get("syncedLyrics"):
            score += 1.5
        try:
            duration = float(item.get("duration") or 0)
            if duration <= 0 or duration > 60 * 60 * 6:
                score -= 15
        except (TypeError, ValueError):
            score -= 4
        result = make_result(item)
        if result:
            ranked.append((score, result))

    if not ranked:
        return None
    score, result = max(ranked, key=lambda entry: entry[0])
    return result if score >= 55 else None


def get_lyrics(artist, title, verbose=True):
    """
    Többlépcsős lyrics keresés.

    1. Pontos előadó + cím
    2. Tisztított előadó + cím
    3. Csak eredeti cím
    4. Csak tisztított cím
    """

    _LRCLIB_STATE.unavailable = False
    cleaned_title = clean_title(title)

    log = print if verbose else lambda *args, **kwargs: None
    log()
    log("🔎 Lyrics keresési stratégia:")
    log(f"   👤 Artist: {artist}")
    log(f"   🎵 Original: {title}")

    if cleaned_title != title:
        log(
            f"   🧹 Cleaned: {cleaned_title}"
        )

    # -----------------------------------------------------
    # 1. Exact artist + title
    # -----------------------------------------------------

    log()
    log("ℹ️ Pontos előadó + cím...")

    result = get_lyrics_exact(
        artist,
        title,
        verbose,
    )

    if result:
        log("✅ Pontos találat!")
        return result

    # -----------------------------------------------------
    # 2. Cleaned title + artist
    # -----------------------------------------------------

    if cleaned_title.lower() != title.lower():

        log()
        log(
            "ℹ️ Tisztított cím + előadó..."
        )

        result = get_lyrics_exact(
            artist,
            cleaned_title,
            verbose,
        )

        if result:
            log("✅ Tisztított címmel megtaláltam!")
            return result

    # 5. Címalapú keresés, mert a SoundCloud-feltöltő gyakran nem az eredeti előadó.
    log()
    log("ℹ️ Keresés csak cím alapján...")

    results = search_lyrics(title, verbose)
    result = find_from_search(results, "", title)

    if result:
        log("✅ Cím alapján megtaláltam!")
        return result

    if cleaned_title.lower() != title.lower():
        log("ℹ️ Keresés csak a tisztított cím alapján...")
        results = search_lyrics(cleaned_title, verbose)
        result = find_from_search(results, "", cleaned_title)

        if result:
            log("✅ Tisztított cím alapján megtaláltam!")
            return result

    # -----------------------------------------------------
    # 3. Search: artist + original title
    # -----------------------------------------------------

    log()
    log("ℹ️ LRCLIB keresés előadó + cím alapján...")

    results = search_lyrics(
        f"{title} {artist}", verbose
    )

    result = find_from_search(
        results,
        artist,
        title,
    )

    if result:
        log("✅ Keresési találat!")
        return result

    # -----------------------------------------------------
    # 4. Search: artist + cleaned title
    # -----------------------------------------------------

    if cleaned_title.lower() != title.lower():

        log()
        log(
            "ℹ️ LRCLIB keresés tisztított cím alapján..."
        )

        results = search_lyrics(
            f"{cleaned_title} {artist}", verbose
        )

        result = find_from_search(
            results,
            artist,
            cleaned_title,
        )

        if result:
            log(
                "✅ Tisztított cím alapján megtaláltam!"
            )
            return result

    # -----------------------------------------------------
    # 7. ONLY TITLE
    # -----------------------------------------------------

    log()
    result = find_from_search(
        results,
        "",
        title,
    )

    if result:
        log("✅ Csak cím alapján megtaláltam!")
        return result

    # -----------------------------------------------------
    # 8. ONLY CLEANED TITLE
    # -----------------------------------------------------

    if cleaned_title.lower() != title.lower():

        log()
        log(
            "ℹ️ Keresés csak a tisztított cím alapján..."
        )

        results = search_lyrics(
            cleaned_title, verbose
        )

        result = find_from_search(
            results,
            "",
            cleaned_title,
        )

        if result:
            log(
                "✅ Csak tisztított cím alapján megtaláltam!"
            )
            return result

    log()
    log("❌ Egyik keresés sem talált lyrics-et.")

    return None


def set_soundcloud_window_icon(root):
    """A Lyrics ablak és a tálca azonos SoundCloud ikont használjon."""
    image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((4, 4, 252, 252), fill=(255, 85, 0, 255))
    draw.ellipse((52, 104, 168, 200), fill="white")
    draw.ellipse((108, 72, 204, 200), fill="white")
    draw.rectangle((52, 152, 204, 200), fill="white")
    icon_path = Path(tempfile.gettempdir()) / f"soundcloud_rpc_icon_{os.getpid()}.ico"
    image.save(icon_path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    try:
        root.iconbitmap(str(icon_path))
        root.iconbitmap(default=str(icon_path))
        if sys.platform == "win32":
            _set_windows_window_icons(root, icon_path)
    except Exception as error:
        print(f"Window icon could not be set: {error}")


def _set_windows_window_icons(root, icon_path):
    """Set both icon sizes on Tk's native window and its taskbar wrapper."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM
    root.update_idletasks()
    child = root.winfo_id()
    wrapper = user32.GetParent(child)
    handles = []
    for kind, width_metric, height_metric in ((0, 49, 50), (1, 11, 12)):
        icon = user32.LoadImageW(None, str(icon_path), 1,
                                 user32.GetSystemMetrics(width_metric),
                                 user32.GetSystemMetrics(height_metric), 0x10)
        if not icon:
            raise OSError("Could not load Windows window icon")
        handles.append(icon)
        for hwnd in (child, wrapper):
            if hwnd:
                user32.SendMessageW(hwnd, 0x80, kind, icon)
    root._soundcloud_icon_handles = handles


def set_windows_app_identity():
    """Give Windows a stable identity for the Lyrics taskbar button."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        result = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Szundik.SoundCloudRPC.Lyrics.Desktop"
        )
        if result != 0:
            print(f"Windows taskbar identity could not be set: {result}")
    except (AttributeError, OSError) as error:
        print(f"Windows taskbar identity could not be set: {error}")


def parse_synced_lyrics(lyrics):
    """LRC sorokat bont időbélyeghez tartozó szövegsorokra.

    Egyes API válaszokban több időbélyeg és dalsor egy fizikai sorba kerül.
    Ilyenkor minden időbélyeg utáni szövegrészt külön lyrics sorként kezelünk.
    """
    parsed = []
    timestamp_pattern = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")

    for line in lyrics.splitlines():
        matches = list(timestamp_pattern.finditer(line))
        if not matches:
            continue

        segments = []
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(line)
            text = line[match.end():end].strip()
            minutes = int(match.group(1))
            seconds = float(match.group(2).replace(":", "."))
            segments.append((minutes * 60 + seconds, text))

        # Repeated timestamps on one line are a common LRC convention:
        # the lyric follows the final timestamp and applies to all of them.
        if len(segments) > 1 and all(not text for _stamp, text in segments[:-1]):
            repeated_text = segments[-1][1]
            parsed.extend((stamp, repeated_text) for stamp, _text in segments)
        else:
            parsed.extend((stamp, text) for stamp, text in segments if text)

    parsed.sort(key=lambda item: item[0])

    # Combine duplicate timestamps into one readable line.
    merged = []
    for timestamp, text in parsed:
        if merged and abs(merged[-1][0] - timestamp) < 0.01:
            if text and text not in merged[-1][1]:
                merged[-1] = (timestamp, f"{merged[-1][1]} {text}".strip())
        else:
            merged.append((timestamp, text))

    return merged


def toggle_media_playback():
    """Toggle playback through the platform's media session controls."""
    if sys.platform.startswith("linux"):
        playerctl = shutil.which("playerctl")
        if not playerctl:
            return False
        try:
            subprocess.Popen([playerctl, "play-pause"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            return False
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        keybd_event = ctypes.windll.user32.keybd_event
        keybd_event(0xB3, 0, 0, 0)
        keybd_event(0xB3, 0, 0x0002, 0)
        return True
    except Exception:
        return False


def animate_progress_bar(root, canvas, item, state, target, animate=True):
    """Simítva követi a lejátszás helyét, és együtt méreteződik az ablakkal."""
    state["target"] = min(1.0, max(0.0, target))
    if not animate:
        if state.get("job") is not None:
            root.after_cancel(state["job"])
            state["job"] = None
        state["ratio"] = state["target"]
        width = max(0, canvas.winfo_width() - 8)
        canvas.coords(item, 4, 4, 4 + width * state["ratio"], 4)
        return
    if state.get("job") is not None:
        return

    def frame():
        width = max(0, canvas.winfo_width() - 8)
        current = state.get("ratio", 0.0)
        difference = state["target"] - current
        current = state["target"] if abs(difference) < 0.002 else current + difference * 0.28
        state["ratio"] = current
        canvas.coords(item, 4, 4, 4 + width * current, 4)
        if abs(state["target"] - current) >= 0.002:
            state["job"] = root.after(16, frame)
        else:
            state["job"] = None

    frame()


def timeline_values(position, duration):
    """Egy közös, korlátozott idővonalérték az időszöveghez és a sávhoz."""
    try:
        position = float(position)
        duration = float(duration)
    except (TypeError, ValueError):
        return 0.0, 0.0, 0.0

    if not math.isfinite(position) or not math.isfinite(duration):
        return 0.0, 0.0, 0.0

    position = max(0.0, position)
    duration = max(0.0, duration)

    # Firefox/SoundCloud may expose the remaining segment length instead of
    # the absolute track duration. If it is less than elapsed time, interpret
    # it as remaining time, not as a 16-second track already at 83 seconds.
    if duration > 0 and duration < position:
        remaining = duration
        total = position + remaining
    else:
        total = duration
        remaining = max(0.0, total - position)

    ratio = min(1.0, position / total) if total > 0 else 0.0
    return position, remaining, ratio


class DurationTracker:
    """Detect whether Firefox reports total duration or remaining duration."""

    def __init__(self):
        self.mode = None
        self.previous_position = None
        self.previous_duration = None

    def total_duration(self, position, reported_duration, duration_hint=0.0,
                       lyric_end=0.0):
        position = max(0.0, position)
        reported_duration = max(0.0, reported_duration)

        if reported_duration > 0 and self.previous_position is not None:
            position_delta = position - self.previous_position
            duration_delta = reported_duration - self.previous_duration
            if 0.35 <= position_delta <= 5.0:
                tolerance = max(0.8, position_delta * 0.25)
                if abs(duration_delta + position_delta) <= tolerance:
                    self.mode = "remaining"
                elif abs(duration_delta) <= 0.6:
                    self.mode = "total"

        if reported_duration > 0:
            if self.mode == "remaining":
                total = position + reported_duration
            elif self.mode == "total":
                total = reported_duration
            elif reported_duration < position:
                self.mode = "remaining"
                total = position + reported_duration
            else:
                total = reported_duration
            self.previous_position = position
            self.previous_duration = reported_duration
        else:
            total = 0.0

        return max(total, position, duration_hint, lyric_end)


# ---------------------------------------------------------
# Main
# ---------------------------------------------------------

class LyricsWindow:
    """Persistent single-window lyrics player with background preloading."""

    def __init__(self, artist, title):
        import tkinter as tk

        self.tk = tk
        self.artist = artist
        self.title = title
        self.track_key = _lyrics_cache_key(artist, title)
        self.request_id = 0
        self.result_queue = queue.Queue()
        self.player_polling = False
        self.settings = load_settings()
        self.duration_tracker = DurationTracker()
        self.last_lyric_index = None
        self.animation_jobs = []
        self.spinner_job = None
        self.shimmer_job = None
        self.shimmer_phase = -42
        self.cover_loading = False
        self.progress_state = {"ratio": 0.0, "target": 0.0, "job": None}
        self.artwork = None
        self.art_photo = None
        self.large_art_photo = None
        self.colors = self.palette_for_image(None)

        self.root = tk.Tk()
        self.keep_open = tk.BooleanVar(
            master=self.root, value=self.settings["keep_open"],
        )
        self.media_controls = tk.BooleanVar(
            master=self.root, value=self.settings["media_controls"],
        )
        self.floating_transparent = tk.BooleanVar(
            master=self.root, value=self.settings["floating_transparent"],
        )
        self.animations_enabled = tk.BooleanVar(
            master=self.root, value=self.settings["animations"],
        )
        self.wave_animation = tk.BooleanVar(
            master=self.root, value=self.settings["wave_animation"],
        )
        self.fullscreen_topmost = tk.BooleanVar(
            master=self.root, value=self.settings["fullscreen_topmost"],
        )
        self.tray_always_visible = tk.BooleanVar(
            master=self.root, value=self.settings["tray_always_visible"],
        )
        self.notifications_enabled = tk.BooleanVar(master=self.root, value=self.settings["notifications"])
        self.artwork_colors = tk.BooleanVar(master=self.root, value=self.settings["artwork_colors"])
        self.check_updates = tk.BooleanVar(master=self.root, value=self.settings["check_updates"])
        self.update_busy = False
        self.claude_version = tk.BooleanVar(
            master=self.root, value=self.settings["claude_version"],
        )
        self.settings_open = False
        self.settings_animation_job = None
        self.header_animation_job = None
        self.overlay = None
        self.fullscreen_view = None
        self.closed = False
        self.mode = "loading"
        self.current_lyrics_result = None
        self.is_playing = False
        self.player_available = False
        self.lyrics_service_unavailable = False
        self.status_message_job = None
        self.track_workers = ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="LyricsTrack",
        )
        self.settings["launch_at_login"] = startup_shortcut_exists()
        self.startup_setting = tk.BooleanVar(
            master=self.root,
            value=self.settings["launch_at_login"],
        )
        self.root.title(f"{title} · SoundCloud Lyrics")
        self.root.geometry("800x610")
        self.root.minsize(540, 480)
        self.root.configure(bg=self.colors["background"])
        set_soundcloud_window_icon(self.root)

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.bind("<Control-c>", lambda _event: self._copy_lyrics())
        self.root.bind("<Control-s>", lambda _event: self._save_lyrics())
        self.root.bind("<F5>", lambda _event: self._retry_lyrics())
        self.root.bind("<F11>", lambda _event: self.open_fullscreen())
        self._set_track_header()
        self._show_loading()
        self._start_track_load(artist, title)
        self.root.after(120, self._drain_results)
        self.root.after(240, self._poll_player)
        if sys.platform == "win32" and getattr(sys, "frozen", False) and self.check_updates.get():
            self.root.after(5000, lambda: self._check_for_update(manual=False))

    @staticmethod
    def palette_for_image(image):
        background = (16, 18, 24)
        accent = (130, 166, 255)
        panel = (29, 33, 43)
        if image is not None:
            try:
                colors = image.convert("RGB").resize((48, 48)).quantize(
                    colors=12,
                ).convert("RGB").getcolors(48 * 48)
                colors = sorted(colors or [], reverse=True)
                candidates = [rgb for _count, rgb in colors if max(rgb) > 52]
                if candidates:
                    chosen = max(
                        candidates,
                        key=lambda rgb: colorsys.rgb_to_hsv(*[v / 255 for v in rgb])[1]
                        * colorsys.rgb_to_hsv(*[v / 255 for v in rgb])[2],
                    )
                    hue, saturation, value = colorsys.rgb_to_hsv(
                        *[v / 255 for v in chosen],
                    )
                    if saturation < 0.16:
                        accent = (165, 180, 205)
                    else:
                        accent = tuple(round(v * 255) for v in colorsys.hsv_to_rgb(
                            hue, max(0.58, saturation), max(0.82, value),
                        ))
                    # Keep surfaces mostly neutral while borrowing a subtle
                    # tint from the cover. This keeps artwork as the focus.
                    background = tuple(round(12 + v * 0.055) for v in chosen)
                    panel = tuple(round(25 + v * 0.075) for v in chosen)
            except Exception:
                pass

        def luminance(rgb):
            channels = [v / 255 for v in rgb]
            linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
                      for v in channels]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def contrast(first, second):
            a, b = sorted((luminance(first), luminance(second)), reverse=True)
            return (a + 0.05) / (b + 0.05)

        # Saturated blues and reds can be too dark against the lyric panel.
        # Mix in white until the text has sufficient contrast on both surfaces.
        for step in range(101):
            amount = step / 100
            candidate = tuple(round(v + (255 - v) * amount) for v in accent)
            if min(contrast(candidate, panel), contrast(candidate, background)) >= 4.5:
                accent = candidate
                break

        def hex_color(rgb):
            return "#%02x%02x%02x" % rgb

        return {
            "background": hex_color(background),
            "panel": hex_color(panel),
            "accent": hex_color(accent),
            "accent_text": "#17191f" if contrast(accent, (23, 25, 31)) >= contrast(accent, (255, 255, 255)) else "#ffffff",
            "muted": "#a6a6a6",
            "foreground": "#f7f7f7",
        }

    @staticmethod
    def rounded_cover(image, size, radius=18):
        image = ImageOps.fit(image.convert("RGB"), (size, size))
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, size - 1, size - 1), radius=radius, fill=255,
        )
        image.putalpha(mask)
        return image

    def _build_ui(self):
        tk = self.tk
        c = self.colors
        self.outer = tk.Frame(self.root, bg=c["background"], padx=30, pady=24)
        self.outer.pack(fill="both", expand=True)

        self.top = tk.Frame(self.outer, bg=c["background"])
        self.top.pack(fill="x")
        self.brand_label = tk.Label(
            self.top, text="SOUNDCLOUD", bg=c["background"], fg=c["accent"],
            font=("Segoe UI", 10, "bold"),
        )
        self.brand_label.pack(side="left")
        self.status = tk.Label(
            self.top, text="●  KAPCSOLÓDÁS", bg=c["background"], fg=c["muted"],
            font=("Segoe UI", 9, "bold"),
        )
        self.status.pack(side="right")
        self.settings_button = tk.Button(
            self.top, text="⚙", command=self._open_settings,
            bg=c["background"], fg=c["muted"], activebackground=c["panel"],
            activeforeground=c["foreground"], relief="flat", borderwidth=0,
            font=("Segoe UI Symbol", 14), cursor="hand2", padx=12,
        )
        self.settings_button.pack(side="right", padx=(8, 12))
        self.fullscreen_button = tk.Button(
            self.top, text="⛶", command=self.open_fullscreen,
            bg=c["background"], fg=c["muted"], activebackground=c["panel"],
            activeforeground=c["accent"], relief="flat", borderwidth=0,
            font=("Segoe UI Symbol", 14), cursor="hand2", padx=10,
        )
        self.fullscreen_button.pack(side="right", padx=(0, 4))
        self.floating_button = tk.Button(
            self.top, text="↗", command=self.open_floating,
            bg=c["background"], fg=c["muted"], activebackground=c["panel"],
            activeforeground=c["accent"], relief="flat", borderwidth=0,
            font=("Segoe UI", 14), cursor="hand2", padx=10,
        )
        self.floating_button.pack(side="right", padx=(0, 4))
        self.floating_button.bind(
            "<Enter>", lambda _event: self.floating_button.configure(
                bg=self.colors["panel"], fg=self.colors["accent"],
            ),
        )
        self.floating_button.bind(
            "<Leave>", lambda _event: self.floating_button.configure(
                bg=self.colors["background"], fg=self.colors["muted"],
            ),
        )
        self.fullscreen_button.bind(
            "<Enter>", lambda _event: self.fullscreen_button.configure(
                bg=self.colors["panel"], fg=self.colors["accent"],
            ),
        )
        self.fullscreen_button.bind(
            "<Leave>", lambda _event: self.fullscreen_button.configure(
                bg=self.colors["background"], fg=self.colors["muted"],
            ),
        )
        self.settings_button.bind(
            "<Enter>", lambda _event: self.settings_button.configure(
                bg=self.colors["panel"], fg=self.colors["accent"],
            ),
        )
        self.settings_button.bind(
            "<Leave>", lambda _event: self.settings_button.configure(
                bg=self.colors["background"], fg=self.colors["muted"],
            ),
        )

        self.settings_panel = tk.Frame(self.outer, bg=c["background"], height=0)
        self.settings_panel.pack(fill="x", pady=(8, 0))
        self.settings_panel.pack_propagate(False)
        self.settings_scrollbar = tk.Scrollbar(self.settings_panel, orient="vertical", width=10)
        self.settings_scrollbar.pack(side="right", fill="y")
        self.settings_canvas = tk.Canvas(
            self.settings_panel, bg=c["panel"], highlightthickness=0, bd=0,
            yscrollcommand=self.settings_scrollbar.set,
        )
        self.settings_canvas.pack(side="left", fill="both", expand=True)
        self.settings_scrollbar.configure(command=self.settings_canvas.yview)
        self.settings_body = tk.Frame(
            self.settings_canvas, bg=c["panel"], padx=16, pady=10,
        )
        self.settings_canvas_window = self.settings_canvas.create_window(
            0, 0, anchor="nw", window=self.settings_body,
        )
        self.settings_body.bind(
            "<Configure>", lambda _event: self.settings_canvas.configure(
                scrollregion=self.settings_canvas.bbox("all"),
            ),
        )
        self.settings_canvas.bind(
            "<Configure>", lambda event: self.settings_canvas.itemconfigure(
                self.settings_canvas_window, width=event.width,
            ),
        )
        self.root.bind("<Configure>", self._resize_settings_panel, add="+")
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind_all(sequence, self._scroll_settings, add="+")
        self.settings_heading = tk.Label(
            self.settings_body, text="BEÁLLÍTÁSOK", bg=c["panel"],
            fg=c["accent"], font=("Segoe UI", 9, "bold"),
        )
        self.settings_heading.pack(anchor="w", pady=(0, 4))
        self.setting_rows = []
        self._add_setting_row(
            self.settings_body, "Indítás bejelentkezéskor",
            "A bridge automatikusan elindul bejelentkezéskor.",
            self.startup_setting, self._toggle_startup,
        )
        self._add_setting_row(
            self.settings_body, "Maradjon nyitva számváltáskor",
            "A lyrics ablak követi az új számot.",
            self.keep_open, self._persist_settings,
        )
        self._add_setting_row(
            self.settings_body, "Lejátszásvezérlő megjelenítése",
            "Play és pause a lyrics ablakból.",
            self.media_controls, self._toggle_media_control,
        )
        self._add_setting_row(
            self.settings_body, "Értesítés új számnál",
            "Asztali értesítés a lejátszott számról.",
            self.notifications_enabled, self._persist_settings,
        )
        self._add_setting_row(
            self.settings_body, "Átlátszó lebegő miniablak",
            "Csak a borító és az árnyékos szöveg látszik.",
            self.floating_transparent, self._toggle_floating_transparency,
        )
        self._add_setting_row(
            self.settings_body, "Finom animációk",
            "Sorváltáskor és a kezelőfelületen animációkat használ.",
            self.animations_enabled, self._toggle_animations,
        )
        self._add_setting_row(
            self.settings_body, "Színek a borító alapján",
            "A felület és a kiemelés színe követi a borítót.",
            self.artwork_colors, self._toggle_artwork_colors,
        )
        self._add_setting_row(
            self.settings_body, "Hullám animáció",
            "Zenére reagál, ha a bővítmény küld hangszinteket.",
            self.wave_animation, self._persist_settings,
        )
        self._add_setting_row(
            self.settings_body, "Fullscreen mindig felül",
            "A teljes képernyős nézet más ablakok felett marad.",
            self.fullscreen_topmost, self._toggle_fullscreen_topmost,
        )
        self._add_setting_row(
            self.settings_body, "Tálcaikon mindig látszik",
            "Szünetben és várakozáskor is elérhető marad a Kilépés.",
            self.tray_always_visible, self._persist_settings,
        )
        if sys.platform == "win32":
            self._add_setting_row(
                self.settings_body, "Frissítések keresése indításkor",
                "A hivatalos GitHub-kiadások között keres új verziót.",
                self.check_updates, self._persist_settings,
            )
            self.update_button = self._make_action_button(
                self.settings_body, "Frissítés keresése", lambda: self._check_for_update(manual=True),
            )
            self.update_button.pack(anchor="w", padx=8, pady=(4, 8))
        self.action_section = tk.Frame(self.settings_body, bg=c["panel"])
        self.action_section.pack(fill="x", pady=(10, 0))
        self.action_separator = tk.Frame(self.action_section, bg=c["muted"], height=1)
        self.action_separator.pack(
            fill="x", pady=(0, 9),
        )
        self.action_section_label = tk.Label(
            self.action_section, text="MŰVELETEK", bg=c["panel"], fg=c["accent"],
            font=("Segoe UI", 8, "bold"),
        )
        self.action_section_label.pack(anchor="w", padx=8, pady=(0, 5))
        self.action_bar = tk.Frame(
            self.action_section, bg=c["panel"], padx=4, pady=2,
        )
        self.action_bar.pack(fill="x")
        self.action_hint = tk.Label(
            self.action_bar, text="Ctrl+C · Ctrl+S · F5",
            bg=c["panel"], fg=c["muted"], font=("Segoe UI", 8),
        )
        self.action_hint.pack(side="left", padx=(4, 10))
        self.save_button = self._make_action_button(
            self.action_bar, "↓  Mentés", self._save_lyrics,
        )
        self.save_button.pack(side="right", padx=(5, 0))
        self.copy_button = self._make_action_button(
            self.action_bar, "⧉  Másolás", self._copy_lyrics,
        )
        self.copy_button.pack(side="right", padx=5)
        self.retry_button = self._make_action_button(
            self.action_bar, "↻  Újrakeresés", self._retry_lyrics,
            primary=True,
        )
        self.retry_button.pack(side="right", padx=5)
        self._set_action_buttons(False)
        self.keep_open.trace_add("write", self._refresh_setting_checks)
        self.media_controls.trace_add("write", self._refresh_setting_checks)
        self.floating_transparent.trace_add("write", self._refresh_setting_checks)
        self.animations_enabled.trace_add("write", self._refresh_setting_checks)
        self.wave_animation.trace_add("write", self._refresh_setting_checks)
        self.fullscreen_topmost.trace_add("write", self._refresh_setting_checks)
        self.tray_always_visible.trace_add("write", self._refresh_setting_checks)
        self.notifications_enabled.trace_add("write", self._refresh_setting_checks)
        self.artwork_colors.trace_add("write", self._refresh_setting_checks)
        self.check_updates.trace_add("write", self._refresh_setting_checks)
        self.startup_setting.trace_add("write", self._refresh_setting_checks)
        self.claude_version.trace_add("write", self._refresh_setting_checks)

        self.header = tk.Frame(self.outer, bg=c["background"])
        self.header.pack(fill="x", pady=(20, 16))
        self.cover_label = tk.Label(
            self.header, bg=c["background"], width=0, height=0,
            padx=0, pady=0, font=("Segoe UI", 28),
        )
        self.cover_label.pack(side="left", padx=(0, 18))
        self.text_frame = tk.Frame(self.header, bg=c["background"])
        self.text_frame.pack(side="left", fill="x", expand=True)
        self.track_caption = tk.Label(
            self.text_frame, text="MOST SZÓL", bg=c["background"], fg=c["accent"],
            font=("Segoe UI", 8, "bold"), anchor="w",
        )
        self.track_caption.pack(fill="x", anchor="w", pady=(0, 3))
        self.title_label = tk.Label(
            self.text_frame, text=self.title, bg=c["background"], fg=c["foreground"],
            font=("Segoe UI Semibold", 20), anchor="w", justify="left",
            wraplength=610,
        )
        self.title_label.pack(fill="x", anchor="w")
        self.artist_label = tk.Label(
            self.text_frame, text=self.artist, bg=c["background"], fg=c["muted"],
            font=("Segoe UI", 12), anchor="w",
        )
        self.artist_label.pack(fill="x", anchor="w", pady=(3, 0))

        self.content_shell = tk.Canvas(
            self.outer, bg=c["background"], highlightthickness=0, bd=0,
        )
        self.content_shell.pack(fill="both", expand=True, pady=(0, 18))
        self.content_card = self.content_shell.create_polygon(
            0, 0, 1, 0, 1, 1, 0, 1, fill=c["panel"], outline="", smooth=True,
        )
        self.content = tk.Frame(self.content_shell, bg=c["panel"], padx=12, pady=8)
        self.content_window = self.content_shell.create_window(
            12, 12, anchor="nw", window=self.content,
        )
        self.content_shell.bind("<Configure>", self._resize_content_card)
        self.content_heading = tk.Frame(self.content, bg=c["panel"])
        self.content_heading.pack(fill="x", padx=8, pady=(2, 0))
        self.content_title = tk.Label(
            self.content_heading, text="DALSZÖVEG", bg=c["panel"],
            fg=c["foreground"], font=("Segoe UI", 9, "bold"), anchor="w",
        )
        self.content_title.pack(side="left")
        self.content_detail = tk.Label(
            self.content_heading, text="KERESÉS", bg=c["panel"],
            fg=c["muted"], font=("Segoe UI", 8, "bold"), anchor="e",
        )
        self.content_detail.pack(side="right")
        self.lyric_canvas = tk.Canvas(
            self.content, bg=c["panel"], highlightthickness=0, bd=0,
        )
        self.lyric_canvas.pack(fill="both", expand=True)
        self.lyric_canvas.bind("<Configure>", self._resize_lyrics)
        self.lyric_items = [
            self.lyric_canvas.create_text(
                0, 0, text="", fill=c["muted"], font=("Segoe UI", 12),
                justify="center", anchor="center", width=660,
            )
            for _ in range(5)
        ]
        self.plain_text = tk.Text(
            self.content, wrap="word", bg=c["panel"], fg=c["foreground"],
            relief="flat", borderwidth=0, padx=18, pady=14,
            font=("Segoe UI", 12), spacing1=3, spacing3=8,
            state="disabled",
        )

        self.spinner = tk.Canvas(
            self.content, width=52, height=52, bg=c["panel"],
            highlightthickness=0,
        )
        self.spinner_arc = self.spinner.create_arc(
            7, 7, 45, 45, start=35, extent=260, style="arc",
            outline=c["accent"], width=4,
        )
        self.loading_label = tk.Label(
            self.content, text="Dalszöveg előtöltése…", bg=c["panel"],
            fg=c["muted"], font=("Segoe UI", 11),
        )

        self.empty_cover = tk.Label(
            self.content, bg=c["panel"], fg=c["muted"],
            font=("Segoe UI", 11), justify="center",
        )

        self.progress_canvas = tk.Canvas(
            self.outer, height=8, bg=c["background"], highlightthickness=0,
        )
        self.progress_canvas.pack(fill="x")
        self.progress_track = self.progress_canvas.create_line(
            4, 4, 4, 4, fill=c["panel"], width=6, capstyle="round",
        )
        self.progress_fill = self.progress_canvas.create_line(
            4, 4, 4, 4, fill=c["accent"], width=6, capstyle="round",
        )
        self.progress_canvas.bind("<Configure>", self._resize_progress)

        self.controls = tk.Frame(self.outer, bg=c["background"])
        self.controls.pack(fill="x", pady=(10, 0))
        self.elapsed = tk.Label(
            self.controls, text="00:00", bg=c["background"], fg=c["foreground"],
            font=("Segoe UI", 10, "bold"),
        )
        self.elapsed.pack(side="left")
        self.play_button = tk.Button(
            self.controls, text="▶  Play", command=toggle_media_playback,
            bg=c["accent"], fg="white", activebackground=c["accent"],
            activeforeground="white", relief="flat", borderwidth=0,
            padx=16, pady=7, font=("Segoe UI", 9, "bold"), cursor="hand2",
        )
        self.play_button.pack(side="right")
        self.play_button.bind(
            "<Enter>", lambda _event: self.play_button.config(relief="raised"),
        )
        self.play_button.bind(
            "<Leave>", lambda _event: self.play_button.config(relief="flat"),
        )
        self.remaining = tk.Label(
            self.controls, text="−00:00", bg=c["background"], fg=c["muted"],
            font=("Segoe UI", 10),
        )
        self.remaining.pack(side="right", padx=(0, 16))
        if not self.media_controls.get():
            self.play_button.pack_forget()
        self.keep_open.trace_add("write", self._persist_settings)
        self.media_controls.trace_add("write", self._persist_settings)

        self.root.bind("<Configure>", self._resize_text)

    def _resize_content_card(self, event):
        width, height = max(1, event.width), max(1, event.height)
        radius = min(20, width / 2, height / 2)
        self.content_shell.coords(
            self.content_card,
            radius, 0, width - radius, 0, width, 0, width, radius,
            width, height - radius, width, height, width - radius, height,
            radius, height, 0, height, 0, height - radius, 0, radius, 0, 0,
        )
        self.content_shell.itemconfigure(
            self.content_window, width=max(1, width - 24), height=max(1, height - 24),
        )

    def _make_action_button(self, parent, text, command, primary=False):
        """Create a compact action button with a restrained hover animation."""
        normal = self.colors["accent"] if primary else self.colors["panel"]
        foreground = self.colors["accent_text"] if primary else self.colors["foreground"]
        button = self.tk.Button(
            parent, text=text, command=command,
            bg=normal, fg=foreground,
            activebackground=self.colors["accent"],
            activeforeground=self.colors["accent_text"],
            relief="flat", borderwidth=0, cursor="hand2",
            padx=10, pady=4, font=("Segoe UI", 9, "bold"),
        )
        button.bind(
            "<Enter>", lambda _event: button.configure(
                bg=self.colors["accent"] if not primary else self.colors["foreground"],
                fg=self.colors["accent_text"] if not primary else self.colors["background"],
            ),
        )
        button.bind(
            "<Leave>", lambda _event: button.configure(
                bg=self.colors["accent"] if primary else self.colors["panel"],
                fg=self.colors["accent_text"] if primary else self.colors["foreground"],
            ),
        )
        return button

    def _set_action_buttons(self, has_lyrics):
        state = "normal" if has_lyrics else "disabled"
        self.copy_button.configure(state=state)
        self.save_button.configure(state=state)
        self.retry_button.configure(state="normal")

    def _set_status_message(self, message, color=None, duration=2400):
        if self.status_message_job is not None:
            try:
                self.root.after_cancel(self.status_message_job)
            except Exception:
                pass
        self.status.configure(text=message, fg=color or self.colors["accent"])
        self.status_message_job = self.root.after(
            duration, lambda: self._restore_status_message(),
        )

    def _refresh_status(self):
        playback = ("VÁRAKOZÁS A LEJÁTSZÓRA" if not self.player_available
                    else "LEJÁTSZÁS" if self.is_playing else "SZÜNETELTETVE")
        details = {
            "loading": "DALSZÖVEG KERESÉSE",
            "synced": "IDŐZÍTETT DALSZÖVEG",
            "plain": "DALSZÖVEG",
            "empty": (
                "A DALSZÖVEG-SZOLGÁLTATÁS NEM ELÉRHETŐ"
                if self.lyrics_service_unavailable
                else "NINCS DALSZÖVEG"
            ),
        }
        detail = details.get(getattr(self, "mode", ""), "")
        text = f"●  {playback}"
        if detail:
            text = f"{text}  ·  {detail}"
        color = (
            self.colors["muted"] if self.mode == "empty"
            else self.colors["accent"] if self.is_playing
            else self.colors["muted"]
        )
        self.status.configure(text=text, fg=color)

    def _restore_status_message(self):
        self.status_message_job = None
        self._refresh_status()

    def _copy_lyrics(self):
        text = self._lyrics_text()
        if not text:
            self._set_status_message("●  NINCS MÁSOLHATÓ DALSZÖVEG", self.colors["muted"])
            return "break"
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update()
            self._set_status_message("●  DALSZÖVEG A VÁGÓLAPON")
        except self.tk.TclError:
            self._set_status_message("●  VÁGÓLAP HIBA", self.colors["muted"])
        return "break"

    def _save_lyrics(self):
        text = self._lyrics_text()
        if not text:
            self._set_status_message("●  NINCS MENTHETŐ DALSZÖVEG", self.colors["muted"])
            return "break"
        from tkinter import filedialog

        safe_name = re.sub(r'[<>:"/\\|?*]+', "_", f"{self.artist} - {self.title}")
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Dalszöveg mentése",
            initialfile=f"{safe_name[:120]}.txt",
            defaultextension=".txt",
            filetypes=(("Szövegfájl", "*.txt"), ("Minden fájl", "*.*")),
        )
        if not path:
            return "break"
        try:
            Path(path).write_text(text + "\n", encoding="utf-8")
        except OSError:
            self._set_status_message("●  MENTÉS SIKERTELEN", self.colors["muted"])
        else:
            self._set_status_message("●  DALSZÖVEG ELMENTVE")
        return "break"

    def _lyrics_text(self):
        if self.mode == "synced" and self.lyric_lines:
            return "\n".join(self.lyric_lines).strip()
        if self.mode == "plain":
            return self.plain_text.get("1.0", "end-1c").strip()
        return ""

    def _retry_lyrics(self):
        if self.closed:
            return "break"
        self._start_track_load(self.artist, self.title, force_refresh=True)
        self._set_status_message("●  ÚJRUKERESÉS…", self.colors["accent"], 1200)
        return "break"

    def _close(self):
        if self.closed:
            return
        self.closed = True
        if self.status_message_job is not None:
            try:
                self.root.after_cancel(self.status_message_job)
            except Exception:
                pass
        if self.overlay is not None:
            try:
                self.overlay.window.destroy()
            except Exception:
                pass
            self.overlay = None
        if self.fullscreen_view is not None:
            try:
                self.fullscreen_view.close()
            except Exception:
                pass
            self.fullscreen_view = None
        self.track_workers.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def _set_track_header(self):
        self.root.title(f"{self.title} · SoundCloud Lyrics")
        self.title_label.config(text=self.title)
        self.artist_label.config(text=self.artist)
        if self.header_animation_job is not None:
            self.root.after_cancel(self.header_animation_job)
            self.header_animation_job = None
        if not self.animations_enabled.get():
            self.title_label.configure(fg=self.colors["foreground"])
            self.artist_label.configure(fg=self.colors["muted"])
            return

        def fade(frame=0):
            self.header_animation_job = None
            progress = min(1.0, frame / 10)
            eased = 1 - (1 - progress) ** 3
            self.title_label.configure(fg=_mix_hex(
                self.colors["background"], self.colors["foreground"], eased,
            ))
            self.artist_label.configure(fg=_mix_hex(
                self.colors["background"], self.colors["muted"], eased,
            ))
            if frame < 10 and not self.closed:
                self.header_animation_job = self.root.after(20, lambda: fade(frame + 1))

        fade()

    def _persist_settings(self, *_args):
        self.settings["keep_open"] = self.keep_open.get()
        self.settings["media_controls"] = self.media_controls.get()
        self.settings["floating_transparent"] = self.floating_transparent.get()
        self.settings["animations"] = self.animations_enabled.get()
        self.settings["wave_animation"] = self.wave_animation.get()
        self.settings["fullscreen_topmost"] = self.fullscreen_topmost.get()
        self.settings["tray_always_visible"] = self.tray_always_visible.get()
        self.settings["notifications"] = self.notifications_enabled.get()
        self.settings["artwork_colors"] = self.artwork_colors.get()
        self.settings["check_updates"] = self.check_updates.get()
        self.settings["claude_version"] = self.claude_version.get()
        try:
            save_settings(self.settings)
        except OSError:
            self.status.config(text="●  BEÁLLÍTÁS MENTÉSE SIKERTELEN")

    def _add_setting_row(self, parent, title, description, variable, command):
        tk = self.tk
        row = tk.Frame(parent, bg=self.colors["panel"], padx=8, pady=5)
        row.pack(fill="x")
        mark = tk.Canvas(
            row, width=22, height=22, bg=self.colors["panel"],
            highlightthickness=1, highlightbackground=self.colors["panel"],
            highlightcolor=self.colors["accent"], takefocus=True, cursor="hand2",
        )
        mark.pack(side="left", padx=(0, 10))
        mark.create_rectangle(3, 3, 19, 19, outline=self.colors["muted"], width=1.5,
                              tags="box")
        mark.create_line(6, 11, 9, 14, 16, 7, fill=self.colors["accent"],
                         width=2.2, smooth=True, state="hidden", tags="check")
        labels = tk.Frame(row, bg=self.colors["panel"])
        labels.pack(side="left", fill="x", expand=True)
        heading = tk.Label(
            labels, text=title, bg=self.colors["panel"],
            fg=self.colors["foreground"], font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        heading.pack(anchor="w")
        detail = tk.Label(
            labels, text=description, bg=self.colors["panel"],
            fg=self.colors["muted"], font=("Segoe UI", 8), anchor="w",
        )
        detail.pack(anchor="w")

        def toggle(_event=None):
            variable.set(not variable.get())
            command()

        for widget in (row, mark, labels, heading, detail):
            widget.bind("<Button-1>", toggle)
            widget.bind("<Enter>", lambda _e, r=row: self._hover_setting(r, True))
            widget.bind("<Leave>", lambda _e, r=row: self._hover_setting(r, False))
        mark.bind("<space>", toggle)
        mark.bind("<Return>", toggle)
        self.setting_rows.append((mark, variable))
        self._draw_setting_check(mark, variable.get())

    def _hover_setting(self, row, active):
        color = self.colors["background"] if active else self.colors["panel"]
        row.configure(bg=color)
        for child in row.winfo_children():
            child.configure(bg=color)
            for nested in child.winfo_children():
                nested.configure(bg=color)

    def _draw_setting_check(self, canvas, checked):
        canvas.itemconfigure("box", outline=(
            self.colors["accent"] if checked else self.colors["muted"]
        ), fill=(self.colors["accent"] if checked else self.colors["panel"]))
        canvas.itemconfigure(
            "check", state=("normal" if checked else "hidden"),
            fill=self.colors["accent_text"],
        )

    def _refresh_setting_checks(self, *_args):
        for canvas, variable in getattr(self, "setting_rows", []):
            self._draw_setting_check(canvas, variable.get())

    def _open_settings(self):
        self.settings_open = not getattr(self, "settings_open", False)
        self.settings_button.configure(text="×" if self.settings_open else "⚙")
        if self.settings_animation_job is not None:
            try:
                self.root.after_cancel(self.settings_animation_job)
            except Exception:
                pass
            self.settings_animation_job = None
        self._animate_settings_panel()

    def _animate_settings_panel(self, frame=0):
        start = self.settings_panel.winfo_height()
        target = self._settings_panel_height() if self.settings_open else 0
        if not self.animations_enabled.get():
            self.settings_panel.configure(height=max(0, target))
            self.settings_animation_job = None
            return
        if frame == 0:
            self.settings_animation_start = start
            self.settings_animation_target = target
        t = min(1.0, (frame + 1) / 12)
        eased = 1 - (1 - t) ** 3
        height = round(
            self.settings_animation_start
            + (self.settings_animation_target - self.settings_animation_start) * eased
        )
        self.settings_panel.configure(height=max(0, height))
        if t < 1.0:
            self.settings_animation_job = self.root.after(
                14, lambda: self._animate_settings_panel(frame + 1),
            )
        else:
            self.settings_animation_job = None

    def _settings_panel_height(self):
        return min(self.settings_body.winfo_reqheight(), max(150, self.root.winfo_height() - 150))

    def _resize_settings_panel(self, event):
        if (event.widget is self.root and self.settings_open
                and self.settings_animation_job is None):
            self.settings_panel.configure(height=self._settings_panel_height())

    def _scroll_settings(self, event):
        if not self.settings_open:
            return None
        widget = event.widget
        while widget is not None and widget is not self.settings_panel:
            widget = getattr(widget, "master", None)
        if widget is None:
            return None
        direction = -1 if getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0 else 1
        self.settings_canvas.yview_scroll(direction, "units")
        return "break"

    def _toggle_startup(self):
        try:
            set_startup_shortcut(self.startup_setting.get())
            self.settings["launch_at_login"] = self.startup_setting.get()
            save_settings(self.settings)
        except Exception:
            self.startup_setting.set(startup_shortcut_exists())
            self.status.config(text="●  AUTOMATIKUS INDÍTÁS HIBÁJA")

    def _toggle_media_control(self):
        if self.media_controls.get():
            self.play_button.pack(side="right")
        else:
            self.play_button.pack_forget()

    def _toggle_floating_transparency(self):
        self._persist_settings()
        if self.overlay is not None:
            self.overlay.set_transparent(self.floating_transparent.get())

    def _toggle_artwork_colors(self):
        self._persist_settings()
        for job in self.animation_jobs:
            try:
                self.root.after_cancel(job)
            except self.tk.TclError:
                pass
        self.animation_jobs.clear()
        artwork = self.artwork if self.artwork_colors.get() else None
        self._apply_palette(self.palette_for_image(artwork))
        self._refresh_status()
        if self.fullscreen_view is not None:
            view = self.fullscreen_view
            view.update_track(view.title, view.artist, view.artwork, view.position,
                              view.duration, view.remaining, view.progress, view.playing,
                              self.colors, view.lyrics, view.lyric_focus_target, view.audio_levels)
        if self.overlay is not None:
            overlay = self.overlay
            overlay.update_track(overlay.title, overlay.artist, self.artwork, overlay.remaining,
                                 overlay.lyrics, overlay.active_slot, self.colors, overlay.progress_target)

    def _toggle_fullscreen_topmost(self):
        self._persist_settings()
        if self.fullscreen_view is not None:
            try:
                self.fullscreen_view.window.attributes("-topmost", self.fullscreen_topmost.get())
            except self.tk.TclError:
                pass

    def _toggle_animations(self):
        self._persist_settings()
        if not self.animations_enabled.get():
            if self.header_animation_job is not None:
                self.root.after_cancel(self.header_animation_job)
                self.header_animation_job = None
                self.title_label.configure(fg=self.colors["foreground"])
                self.artist_label.configure(fg=self.colors["muted"])
            if self.settings_animation_job is not None:
                self.root.after_cancel(self.settings_animation_job)
                self.settings_animation_job = None
                self._animate_settings_panel()
            if self.mode == "synced":
                self._render_current_line(self.last_line or 0)

    def open_fullscreen(self):
        if self.closed:
            return "break"
        if self.fullscreen_view is not None:
            try:
                self.fullscreen_view.window.deiconify()
                self.fullscreen_view.window.lift()
                return "break"
            except Exception:
                self.fullscreen_view = None
        try:
            self.fullscreen_view = FullscreenLyricsView(self)
        except Exception as error:
            self.fullscreen_view = None
            self._set_status_message(
                f"●  FULLSCREEN HIBA: {str(error)[:52]}", self.colors["muted"],
            )
        return "break"

    def close_fullscreen(self):
        if self.fullscreen_view is not None:
            self.fullscreen_view.close()
            self.fullscreen_view = None
        return "break"

    def open_floating(self):
        if getattr(self, "overlay", None) is not None:
            try:
                self.overlay.window.lift()
                return
            except Exception:
                self.overlay = None
        try:
            self.overlay = FloatingLyricsOverlay(
                self, self.colors, self.floating_transparent.get(),
            )
            # Keep the owner minimized rather than withdrawn: on some Windows/Tk
            # combinations withdrawing the owner also hides its borderless child.
            self.root.iconify()
            self.overlay.window.deiconify()
            self.overlay.window.attributes("-topmost", True)
            self.overlay.window.lift()
        except Exception as error:
            self.overlay = None
            self.root.deiconify()
            self.status.config(text=f"●  MINIABLAK HIBA: {str(error)[:70]}")

    def _show_loading(self):
        self.current_lyrics_result = None
        self.lyrics_service_unavailable = False
        self.content_detail.configure(text="KERESÉS")
        self._set_action_buttons(False)
        self.lyric_canvas.pack_forget()
        self.plain_text.pack_forget()
        self.empty_cover.pack_forget()
        self.spinner.pack(expand=True, pady=(40, 8))
        self.loading_label.pack(pady=(0, 40))
        self._refresh_status()

    def _animate_spinner(self):
        self.spinner_job = None
        if getattr(self, "mode", None) != "loading":
            return
        self.spinner.itemconfigure(
            self.spinner_arc,
            start=(time.monotonic() * 220) % 360,
        )
        self.spinner_job = self.root.after(24, self._animate_spinner)

    def _start_track_load(self, artist, title, force_refresh=False):
        self.request_id += 1
        request_id = self.request_id
        track_key = _lyrics_cache_key(artist, title)
        _, cached_lyrics = (
            load_lyrics_cache(artist, title)
            if force_refresh else (False, None)
        )
        if force_refresh and cached_lyrics is None:
            # Clear stale negative results so an explicit retry can search again.
            invalidate_lyrics_cache(artist, title)
        cached_artwork = load_artwork_cache(artist, title)
        self.artist = artist
        self.title = title
        self.mode = "loading"
        self.current_lyrics_result = None
        self.duration_tracker = DurationTracker()
        self.duration_hint = None
        self.last_line = None
        self.lyric_times = []
        self.lyric_lines = []
        for job in self.animation_jobs:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

        self.animation_jobs.clear()
        self.progress_state["ratio"] = 0.0
        self.progress_state["target"] = 0.0
        if self.progress_state.get("job") is not None:
            try:
                self.root.after_cancel(self.progress_state["job"])
            except Exception:
                pass
            self.progress_state["job"] = None
        self.progress_canvas.coords(self.progress_fill, 4, 4, 4, 4)
        self.artwork = cached_artwork
        self.cover_loading = cached_artwork is None
        # Detach Tk widgets from the previous PhotoImages before releasing
        # their Python references. In particular, empty_cover still displays
        # the previous track's large cover after a no-lyrics result; dropping
        # large_art_photo first leaves Tcl pointing at a deleted pyimage.
        self.cover_label.configure(image="")
        self.empty_cover.configure(image="")
        self.cover_label.image = None
        self.empty_cover.image = None
        self.art_photo = None
        self.large_art_photo = None
        self._apply_palette(self.palette_for_image(cached_artwork if self.artwork_colors.get() else None))
        self._set_cover_image()
        self._set_track_header()
        self._show_loading()
        self._clear_auxiliary_lyrics()
        if self.spinner_job is None:
            self._animate_spinner()

        # Commit the key only after the visible state is reset successfully.
        # If Tk raises during a redraw, the next player poll will retry the
        # transition instead of believing the new track is already loaded.
        self.track_key = track_key

        def load_cover():
            try:
                if request_id != self.request_id:
                    return
                current = get_current_song()
                if request_id != self.request_id:
                    return
                artwork_url = ""
                if current and _lyrics_cache_key(
                    current.get("artist", ""), current.get("title", ""),
                ) == track_key:
                    artwork_url = str(current.get("artwork", "")).strip()
                cover, palette = self._fetch_cover(artwork_url)
                if cover is not None:
                    save_artwork_cache(artist, title, cover)
                self.result_queue.put((request_id, "cover", cover, palette))
            except Exception:
                self.result_queue.put((request_id, "cover", None, None))

        def load_lyrics():
            try:
                if request_id != self.request_id:
                    return
                cached, result = (False, None) if force_refresh else load_lyrics_cache(
                    artist, title, wait_seconds=12,
                )
                if not cached:
                    if request_id != self.request_id:
                        return
                    result = get_lyrics(artist, title, verbose=False)
                    if request_id != self.request_id:
                        return
                    if result is None and force_refresh and cached_lyrics is not None:
                        # Keep a known good result if the live lookup is down.
                        result = cached_lyrics
                        _LRCLIB_STATE.unavailable = False
                    if result is not None or not getattr(_LRCLIB_STATE, "unavailable", False):
                        save_lyrics_cache(artist, title, result)
                    else:
                        clear_pending_lyrics_cache(artist, title)
                else:
                    _LRCLIB_STATE.unavailable = False
                payload = {
                    "lyrics": result,
                    "unavailable": bool(getattr(_LRCLIB_STATE, "unavailable", False)),
                }
                self.result_queue.put((request_id, "lyrics", payload, None))
            except Exception:
                self.result_queue.put((
                    request_id, "lyrics",
                    {"lyrics": None, "unavailable": True}, None,
                ))

        self.track_workers.submit(load_cover)
        self.track_workers.submit(load_lyrics)

    def _clear_auxiliary_lyrics(self):
        """Clear old-track text immediately when a new track starts loading."""
        if self.overlay is not None:
            self.overlay.update_track(
                self.title, self.artist, self.artwork, 0.0,
                [], 0, self.colors, 0.0,
            )
        if self.fullscreen_view is not None:
            self.fullscreen_view.update_track(
                self.title, self.artist, self.artwork,
                0.0, 0.0, 0.0, 0.0, False,
                self.colors, [], 0,
            )

    @staticmethod
    def _fetch_cover(url):
        if not url:
            return None, None
        try:
            image = fetch_best_cover(url, timeout=8)
            if image is None:
                return None, None
            return image, LyricsWindow.palette_for_image(image)
        except Exception:
            return None, None

    def _check_for_update(self, manual=False):
        if self.closed or self.update_busy or (not manual and not self.check_updates.get()):
            return
        self.update_busy = True

        def worker():
            try:
                self.result_queue.put((None, "update_check", updater.check_for_update(), (manual, None)))
            except Exception as error:
                self.result_queue.put((None, "update_check", None, (manual, str(error))))

        threading.Thread(target=worker, daemon=True, name="UpdateCheck").start()

    def _handle_update_result(self, kind, result, detail):
        from tkinter import messagebox
        if kind == "update_check":
            self.update_busy = False
            manual, error = detail
            if error:
                if manual:
                    messagebox.showerror("Frissítés", "Nem sikerült ellenőrizni a frissítéseket. Próbáld újra később.", parent=self.root)
                return
            if result is None:
                if manual:
                    messagebox.showinfo("Frissítés", "Nincs újabb stabil verzió.", parent=self.root)
                return
            if result["installer"] is None:
                if messagebox.askyesno("Frissítés", f"Elérhető a {result['version']} verzió. Megnyitod a hivatalos kiadási oldalt?", parent=self.root):
                    webbrowser.open(result["page"])
                return
            if not messagebox.askyesno("Frissítés", f"Elérhető a {result['version']} verzió. Letöltöd és elindítod a telepítőjét?", parent=self.root):
                return
            self.update_busy = True

            def download():
                try:
                    path = updater.download_installer(result["installer"])
                    self.result_queue.put((None, "update_download", path, None))
                except Exception as error:
                    self.result_queue.put((None, "update_download", None, str(error)))

            threading.Thread(target=download, daemon=True, name="UpdateDownload").start()
        else:
            self.update_busy = False
            if detail:
                messagebox.showerror("Frissítés", "A telepítő letöltése vagy ellenőrzése nem sikerült.", parent=self.root)
                return
            try:
                subprocess.Popen([str(result)], close_fds=True)
            except OSError:
                messagebox.showerror("Frissítés", "A telepítőt nem sikerült elindítani.", parent=self.root)

    def _drain_results(self):
        if self.closed:
            return
        try:
            while True:
                request_id, kind, result, palette = self.result_queue.get_nowait()
                if kind in ("update_check", "update_download"):
                    self._handle_update_result(kind, result, palette)
                    continue
                if kind == "player":
                    try:
                        self._update_player_state(result)
                    except Exception as error:
                        # Do not silently lose a track change. The next player
                        # poll will retry the transition while the error stays
                        # visible in the status bar.
                        self.track_key = None
                        self._set_status_message(
                            f"●  FRISSÍTÉSI HIBA: {str(error)[:55]}",
                            self.colors["accent"], 5000,
                        )
                    continue
                if request_id != self.request_id:
                    continue
                if kind == "cover":
                    self.cover_loading = False
                    if result is not None:
                        self.artwork = result
                        if palette:
                            self._apply_palette(palette if self.artwork_colors.get() else self.palette_for_image(None))
                    self._set_cover_image()
                    if self.mode == "empty":
                        self._display_lyrics(
                            self.current_lyrics_result,
                            self.lyrics_service_unavailable,
                        )
                else:
                    if isinstance(result, dict) and "lyrics" in result:
                        self._display_lyrics(
                            result["lyrics"], result.get("unavailable", False),
                        )
                    else:
                        self._display_lyrics(result)
        except queue.Empty:
            pass
        except Exception as error:
            self._set_status_message(
                f"●  DALSZÖVEG-FRISSÍTÉSI HIBA: {str(error)[:45]}",
                self.colors["accent"], 5000,
            )
        if not self.closed:
            self.root.after(120, self._drain_results)

    def _apply_palette(self, palette):
        self.colors = palette
        self.root.configure(bg=palette["background"])
        self.outer.configure(bg=palette["background"])
        self.top.configure(bg=palette["background"])
        self.header.configure(bg=palette["background"])
        self.text_frame.configure(bg=palette["background"])
        self.track_caption.configure(bg=palette["background"], fg=palette["accent"])
        self.controls.configure(bg=palette["background"])
        self.content_shell.configure(bg=palette["background"])
        self.content_shell.itemconfigure(self.content_card, fill=palette["panel"])
        self.content.configure(bg=palette["panel"])
        self.content_heading.configure(bg=palette["panel"])
        self.content_title.configure(bg=palette["panel"], fg=palette["foreground"])
        self.content_detail.configure(bg=palette["panel"], fg=palette["muted"])
        self.action_bar.configure(bg=palette["panel"])
        self.action_hint.configure(bg=palette["panel"], fg=palette["muted"])
        self.lyric_canvas.configure(bg=palette["panel"])
        self.plain_text.configure(
            bg=palette["panel"], fg=palette["foreground"],
        )
        self.spinner.configure(bg=palette["panel"])
        self.spinner.itemconfigure(self.spinner_arc, outline=palette["accent"])
        self.loading_label.configure(bg=palette["panel"])
        self.empty_cover.configure(
            bg=palette["panel"], fg=palette["foreground"],
        )
        self.progress_canvas.configure(bg=palette["background"])
        self.progress_canvas.itemconfigure(
            self.progress_track, fill=palette["panel"],
        )
        self.progress_canvas.itemconfigure(
            self.progress_fill, fill=palette["accent"],
        )
        for item in self.lyric_items:
            self.lyric_canvas.itemconfigure(item, fill=palette["muted"])
        self.status.configure(fg=palette["accent"])
        self.title_label.configure(
            bg=palette["background"], fg=palette["foreground"],
        )
        self.artist_label.configure(bg=palette["background"], fg=palette["muted"])
        self.cover_label.configure(bg=palette["background"])
        self.elapsed.configure(bg=palette["background"], fg=palette["foreground"])
        self.remaining.configure(bg=palette["background"], fg=palette["muted"])
        self.play_button.configure(
            bg=palette["accent"], activebackground=palette["accent"],
        )
        self.settings_panel.configure(bg=palette["background"])
        self.settings_canvas.configure(bg=palette["panel"])
        self.settings_body.configure(bg=palette["panel"])
        self.settings_heading.configure(bg=palette["panel"], fg=palette["accent"])
        self.action_section.configure(bg=palette["panel"])
        self.action_separator.configure(bg=palette["muted"])
        self.action_section_label.configure(
            bg=palette["panel"], fg=palette["accent"],
        )
        for canvas, variable in self.setting_rows:
            canvas.configure(bg=palette["panel"])
            self._draw_setting_check(canvas, variable.get())
            row = canvas.master
            row.configure(bg=palette["panel"])
            labels = canvas.master.winfo_children()[1]
            labels.configure(bg=palette["panel"])
            for label in labels.winfo_children():
                label.configure(
                    bg=palette["panel"],
                    fg=palette["foreground"] if label == labels.winfo_children()[0]
                    else palette["muted"],
                )
        self.brand_label.configure(
            bg=palette["background"], fg=palette["accent"],
        )
        self.floating_button.configure(
            bg=palette["background"], fg=palette["muted"],
            activebackground=palette["panel"], activeforeground=palette["accent"],
        )
        self.fullscreen_button.configure(
            bg=palette["background"], fg=palette["muted"],
            activebackground=palette["panel"], activeforeground=palette["accent"],
        )
        self.status.configure(
            bg=palette["background"], fg=palette["accent"],
        )
        self.play_button.configure(
            fg=palette["accent_text"], activeforeground=palette["accent_text"],
        )
        for button, primary in (
            (self.retry_button, True),
            (self.copy_button, False),
            (self.save_button, False),
        ):
            normal = palette["accent"] if primary else palette["panel"]
            foreground = palette["accent_text"] if primary else palette["foreground"]
            button.configure(
                bg=normal, fg=foreground,
                activebackground=palette["accent"],
                activeforeground=palette["accent_text"],
            )
        if hasattr(self, "update_button"):
            self.update_button.configure(bg=palette["panel"], fg=palette["foreground"],
                                         activebackground=palette["accent"],
                                         activeforeground=palette["accent_text"])
        if (getattr(self, "mode", None) == "synced"
                and getattr(self, "last_line", None) is not None):
            self._render_current_line(self.last_line)

    def _set_cover_image(self):
        if self.artwork is None:
            self.large_art_photo = None
            if self.cover_loading and self.shimmer_job is None:
                self.shimmer_phase = -42
                self._animate_cover_skeleton()
            elif not self.cover_loading:
                if self.shimmer_job is not None:
                    try:
                        self.root.after_cancel(self.shimmer_job)
                    except Exception:
                        pass
                    self.shimmer_job = None
                self.cover_label.configure(
                    image="", text="♪", fg=self.colors["muted"],
                    bg=self.colors["panel"],
                )
            return
        if self.shimmer_job is not None:
            try:
                self.root.after_cancel(self.shimmer_job)
            except Exception:
                pass
            self.shimmer_job = None
        small = ImageTk.PhotoImage(self.rounded_cover(self.artwork, 88, 16))
        self.cover_label.configure(image=small, text="")
        self.cover_label.image = small
        self.art_photo = small
        large = ImageTk.PhotoImage(self.rounded_cover(self.artwork, 210, 24))
        self.large_art_photo = large

    def _animate_cover_skeleton(self):
        self.shimmer_job = None
        if self.artwork is not None or not self.cover_loading:
            return

        size = 88
        base = tuple(
            int(self.colors["panel"][index:index + 2], 16)
            for index in (1, 3, 5)
        )
        frame = Image.new("RGBA", (size, size), (*base, 255))
        draw = ImageDraw.Draw(frame)
        for x in range(size):
            strength = max(0.0, 1.0 - abs(x - self.shimmer_phase) / 30)
            color = tuple(
                round(channel + (225 - channel) * strength * 0.48)
                for channel in base
            )
            draw.line((x, 0, x, size - 1), fill=(*color, 255))

        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, size - 1, size - 1), radius=16, fill=255,
        )
        frame.putalpha(mask)
        photo = ImageTk.PhotoImage(frame)
        self.cover_label.configure(image=photo, text="")
        self.cover_label.image = photo
        self.art_photo = photo

        self.shimmer_phase += 6
        if self.shimmer_phase > size + 30:
            self.shimmer_phase = -42
        self.shimmer_job = self.root.after(35, self._animate_cover_skeleton)

    def _display_lyrics(self, result, service_unavailable=False):
        if not isinstance(result, dict):
            result = None
        self.current_lyrics_result = result
        self.lyrics_service_unavailable = bool(service_unavailable)
        self.spinner.pack_forget()
        self.loading_label.pack_forget()
        self.plain_text.pack_forget()
        self.lyric_canvas.pack_forget()
        self.empty_cover.pack_forget()

        if result and result.get("synced"):
            parsed = parse_synced_lyrics(result["synced"])
            self.lyric_times = [timestamp for timestamp, _ in parsed]
            self.lyric_lines = [text for _, text in parsed]
            if self.lyric_lines:
                self.mode = "synced"
                self.content_detail.configure(text="IDŐZÍTETT")
                self.last_line = None
                self.lyric_canvas.pack(fill="both", expand=True)
                self._render_current_line(0, animate=False)
                self._refresh_status()
                self.duration_hint = result.get("duration")
                self._set_action_buttons(True)
                return

        if result and result.get("plain"):
            self.mode = "plain"
            self.content_detail.configure(text="TELJES SZÖVEG")
            self.duration_hint = result.get("duration")
            self.plain_text.configure(state="normal")
            self.plain_text.delete("1.0", "end")
            self.plain_text.insert("1.0", result["plain"])
            self.plain_text.configure(state="disabled")
            self.plain_text.pack(fill="both", expand=True)
            self._refresh_status()
            self._set_action_buttons(True)
            return

        self.mode = "empty"
        self.content_detail.configure(text="NEM ELÉRHETŐ" if service_unavailable else "NINCS TALÁLAT")
        self.duration_hint = result.get("duration") if result else None
        empty_message = (
            "A DALSZÖVEG-SZOLGÁLTATÁS NEM ELÉRHETŐ"
            if service_unavailable else "EHHEZ A SZÁMHOZ NINCS DALSZÖVEG"
        )
        self.empty_cover.configure(
            image=self.large_art_photo or "",
            text=(
                f"{self.title}\n{self.artist}\n\n{empty_message}\n"
                "Újrakeresés a Beállításokban"
                if self.large_art_photo else
                f"♪\n{self.title}\n{self.artist}\n\n{empty_message}\n"
                "Újrakeresés a Beállításokban"
            ),
            compound="top",
            fg=self.colors["foreground"],
            bg=self.colors["panel"],
            font=("Segoe UI Semibold", 13),
            wraplength=500,
        )
        self.empty_cover.pack(expand=True, pady=12)
        self._refresh_status()
        self._set_action_buttons(False)

    def _render_current_line(self, active_index, animate=False, direction=1):
        animate = animate and self.animations_enabled.get()
        for job in self.animation_jobs:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self.animation_jobs.clear()

        width = self.lyric_canvas.winfo_width()
        height = self.lyric_canvas.winfo_height()
        if width < 160 or height < 120:
            return
        animate = animate and height >= 120 and width >= 160
        row_height = height / 6
        # Keep the current line centered even at the beginning and end of a
        # song. Empty slots provide breathing room around short lyrics.
        first_index = max(0, min(active_index, len(self.lyric_lines) - 1)) - 2
        active_size = max(16, min(25, int(width / 30)))
        secondary_size = max(11, min(15, int(width / 48)))
        for slot, item in enumerate(self.lyric_items):
            index = first_index + slot
            active = index == active_index
            text = (
                self.lyric_lines[index]
                if 0 <= index < len(self.lyric_lines)
                else ""
            )
            target_color = self.colors["accent"] if active else self.colors["muted"]
            start_color = self.colors["panel"] if animate else target_color
            self.lyric_canvas.itemconfigure(
                item, text=text, fill=start_color,
                font=("Segoe UI Semibold", active_size, "bold") if active
                else ("Segoe UI", secondary_size),
                width=max(100, width - 72),
            )
            target_y = row_height * (slot + 1)
            if animate:
                offset = min(48, 18 + abs(direction) * 10)
                start_y = target_y + (offset if direction >= 0 else -offset)
                self.lyric_canvas.coords(item, width / 2, start_y)
                delay = (4 - slot) * 24

                def animate_item(
                    item=item,
                    start=start_y,
                    target=target_y,
                    from_color=start_color,
                    to_color=target_color,
                    delay=delay,
                ):
                    def begin():
                        def frame(n=0):
                            progress = min(1.0, n / 12)
                            eased = 1 - (1 - progress) ** 3
                            y = start + (target - start) * eased
                            from_rgb = tuple(
                                int(from_color[i:i + 2], 16)
                                for i in (1, 3, 5)
                            )
                            to_rgb = tuple(
                                int(to_color[i:i + 2], 16)
                                for i in (1, 3, 5)
                            )
                            color = "#" + "".join(
                                f"{round(a + (b - a) * eased):02x}"
                                for a, b in zip(from_rgb, to_rgb)
                            )
                            self.lyric_canvas.itemconfigure(item, fill=color)
                            self.lyric_canvas.coords(
                                item, self.lyric_canvas.winfo_width() / 2, y,
                            )
                            if progress < 1:
                                self.animation_jobs.append(
                                    self.root.after(16, lambda: frame(n + 1))
                                )
                        frame()
                    self.animation_jobs.append(
                        self.root.after(max(0, delay), begin),
                    )
                animate_item()
            else:
                self.lyric_canvas.coords(
                    item, width / 2, target_y,
                )

    def _resize_text(self, event):
        if event.widget is self.root and hasattr(self, "title_label"):
            self.title_label.configure(wraplength=max(300, event.width - 150))

    def _resize_lyrics(self, _event=None):
        if getattr(self, "mode", None) == "synced":
            self._render_current_line(
                self.last_line if self.last_line is not None else 0,
            )

    def _resize_progress(self, _event=None):
        width = self.progress_canvas.winfo_width()
        if width > 1:
            track_width = max(0, width - 8)
            self.progress_canvas.coords(
                self.progress_track, 4, 4, 4 + track_width, 4,
            )
            self.progress_canvas.coords(
                self.progress_fill, 4, 4,
                4 + track_width * self.progress_state["ratio"], 4,
            )

    def _poll_player(self):
        if self.closed:
            return
        try:
            if not self.player_polling:
                self.player_polling = True
                threading.Thread(
                    target=self._fetch_player_snapshot,
                    daemon=True,
                    name="LyricsPlayerPoll",
                ).start()
            if not self.closed and self.root.winfo_exists():
                self.root.after(250, self._poll_player)
        except Exception:
            pass

    def _fetch_player_snapshot(self):
        try:
            current = get_current_song()
        except Exception:
            current = None
        self.result_queue.put((None, "player", current, None))
        self.player_polling = False

    def _update_player_state(self, current):
        if not current:
            self.player_available = False
            self.is_playing = False
            self._refresh_status()
            self.play_button.config(text="▶  Play")
            if self.fullscreen_view is not None:
                self.fullscreen_view.playback_unavailable()
            return
        if current:
            self.player_available = True
            artist = str(current.get("artist", "")).strip()
            title = str(current.get("title", "")).strip()
            key = _lyrics_cache_key(artist, title)
            if key != self.track_key:
                if not self.keep_open.get():
                    self.root.destroy()
                    return
                self._start_track_load(artist, title)

            try:
                position = max(0.0, float(current.get("position", 0.0)))
            except (TypeError, ValueError):
                position = 0.0
            try:
                duration = max(0.0, float(current.get("duration", 0.0)))
            except (TypeError, ValueError):
                duration = 0.0

            try:
                duration_hint = max(0.0, float(self.duration_hint or 0.0))
            except (TypeError, ValueError):
                duration_hint = 0.0
            lyric_end = self.lyric_times[-1] + 3.0 if self.lyric_times else 0.0
            duration = self.duration_tracker.total_duration(
                position, duration, duration_hint, lyric_end,
            )

            position, remaining, ratio = timeline_values(position, duration)
            self.elapsed.config(text=self._format_time(position))
            self.remaining.config(text=f"−{self._format_time(remaining)}")
            playing = bool(current.get("playing", False))
            self.is_playing = playing
            self._refresh_status()
            self.play_button.config(text="Ⅱ  Pause" if playing else "▶  Play")

            if self.mode == "synced" and self.lyric_times:
                active = bisect_right(
                    self.lyric_times, max(0.0, position + SYNC_LEAD_SECONDS),
                ) - 1
                if active != self.last_line:
                    previous = self.last_line
                    animate = previous is not None
                    direction = 1 if previous is None or active >= previous else -1
                    self.last_line = active
                    self._render_current_line(
                        active, animate=animate, direction=direction,
                    )

            animate_progress_bar(
                self.root, self.progress_canvas, self.progress_fill,
                self.progress_state, ratio, self.animations_enabled.get(),
            )
            if self.overlay is not None:
                overlay_lyrics = ""
                overlay_lines = []
                active_slot = 0
                if self.mode == "synced" and self.lyric_lines:
                    active = self.last_line if self.last_line is not None else 0
                    start = max(0, min(active - 2, len(self.lyric_lines) - 5))
                    overlay_lines = self.lyric_lines[start:start + 5]
                    active_slot = max(0, active - start)
                    overlay_lyrics = "\n".join(overlay_lines)
                elif self.mode == "plain":
                    overlay_lyrics = self.plain_text.get("1.0", "end-1c")
                    overlay_lines = overlay_lyrics.splitlines()[:5]
                self.overlay.update_track(
                    self.title, self.artist, self.artwork, remaining,
                    overlay_lines, active_slot, self.colors, ratio,
                )
            if self.fullscreen_view is not None:
                fullscreen_lines = []
                fullscreen_focus = 0.0
                if self.mode == "synced" and self.lyric_lines:
                    fullscreen_lines = self.lyric_lines
                    fullscreen_focus = self._lyric_focus(position)
                elif self.mode == "plain":
                    fullscreen_lines = self.plain_text.get(
                        "1.0", "end-1c",
                    ).splitlines()[:5]
                self.fullscreen_view.update_track(
                    self.title, self.artist, self.artwork,
                    position, duration, remaining, ratio, playing,
                    self.colors, fullscreen_lines, fullscreen_focus,
                    current.get("audio_levels"),
                )

    def _lyric_focus(self, position):
        """Return the active timed line; fullscreen animates between indices."""
        times = self.lyric_times
        if not times:
            return 0.0
        moment = max(0.0, position + SYNC_LEAD_SECONDS)
        return float(max(0, bisect_right(times, moment) - 1))

    @staticmethod
    def _format_time(value):
        return format_timestamp(value)

    def run(self):
        self.root.mainloop()


def _mix_hex(first, second, amount):
    """Blend two #rrggbb colours. 0 gives the first, 1 gives the second."""
    amount = max(0.0, min(1.0, amount))
    a = [int(first[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(second[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(
        f"{round(x + (y - x) * amount):02x}" for x, y in zip(a, b)
    )


class FullscreenLyricsView:
    """SoundCloud TV-inspired fullscreen player with a cinematic backdrop."""

    def __init__(self, owner):
        self.owner = owner
        self.tk = owner.tk
        self.window = self.tk.Toplevel(owner.root)
        self.window.configure(bg="#050608")
        self.window.attributes("-topmost", owner.fullscreen_topmost.get())
        try:
            self.window.attributes("-fullscreen", True)
        except self.tk.TclError:
            self.window.geometry(
                f"{self.window.winfo_screenwidth()}x{self.window.winfo_screenheight()}+0+0",
            )

        self.canvas = self.tk.Canvas(
            self.window, bg="#050608", highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_resize)
        self.window.bind("<Escape>", lambda _event: self.close())
        self.window.bind("<F11>", lambda _event: self.close())
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        self.title = owner.title
        self.artist = owner.artist
        self.artwork = None
        self.position = 0.0
        self.duration = 0.0
        self.remaining = 0.0
        self.progress = 0.0
        self.playing = False
        self.colors = owner.colors
        self.lyrics = []
        self.artwork_key = None
        self.background_photo = None
        self.cover_photo = None
        self.image_size = None
        self.prepared_artwork_key = None
        self.render_key = None
        self.waveform = []
        self.audio_levels = None
        self.wave_envelope = [0.0] * 12
        self.wave_items = []
        self.wave_geometry = None
        self.wave_active_bars = None
        self.wave_job = None
        self.wave_was_moving = False
        self.lyric_focus = 0.0
        self.lyric_focus_target = 0.0
        self.lyric_velocity = 0.0
        self.lyric_items = {}
        self.lyric_items_key = None
        self.lyric_font_index = None
        self.lyric_job = None
        self._lyrics_center_x = 0
        self._lyrics_center_y = 0
        self._lyrics_width = 0
        self._set_waveform(self.artist, self.title)
        self.update_track(
            owner.title, owner.artist, owner.artwork,
            0.0, 0.0, 0.0, 0.0, False, owner.colors, [], 0,
        )
        self.window.focus_force()
        self._wave_tick()

    def close(self):
        if self.wave_job is not None:
            try:
                self.window.after_cancel(self.wave_job)
            except self.tk.TclError:
                pass
            self.wave_job = None
        if self.lyric_job is not None:
            try:
                self.window.after_cancel(self.lyric_job)
            except Exception:
                pass
            self.lyric_job = None
        try:
            self.window.destroy()
        except Exception:
            pass
        if self.owner.fullscreen_view is self:
            self.owner.fullscreen_view = None

    def _on_resize(self, _event=None):
        self.render_key = None
        self._draw()

    def _set_waveform(self, artist, title):
        self.wave_envelope = [0.0] * 12
        seed = int(hashlib.sha256(
            f"{artist}\n{title}".encode("utf-8"),
        ).hexdigest()[:8], 16)
        self.waveform = [
            0.22 + ((seed >> (index % 24)) & 31) / 48
            for index in range(72)
        ]

    def _wave_tick(self):
        self.wave_job = None
        try:
            moving = (self.playing and self.owner.animations_enabled.get()
                      and self.owner.wave_animation.get())
            if self.wave_geometry and (moving or self.wave_was_moving):
                left, center, height, step, width = self.wave_geometry
                phase = time.monotonic() * 2.4
                levels = self.audio_levels if moving else None
                if levels is not None:
                    self.wave_envelope = [
                        old * 0.82 + new * 0.18
                        for old, new in zip(self.wave_envelope, levels)
                    ]
                for index, (item, value) in enumerate(zip(self.wave_items, self.waveform)):
                    if levels is not None:
                        level = self.wave_envelope[index % len(self.wave_envelope)]
                        factor = 0.35 + 0.95 * level
                    else:
                        # Without browser levels use a clearly documented decorative fallback.
                        factor = 0.78 + 0.22 * math.sin(phase + index * 0.28) if moving else 1.0
                    bar_height = max(4, int(height * value * factor))
                    x = left + index * step
                    self.canvas.coords(item, x, center - bar_height // 2,
                                       x + width, center + bar_height // 2)
            self.wave_was_moving = moving
            self.wave_job = self.window.after(33 if moving else 250, self._wave_tick)
        except self.tk.TclError:
            self.wave_job = None

    def update_track(
        self, title, artist, artwork, position, duration, remaining,
        progress, playing, colors, lyrics, lyric_focus, audio_levels=None,
    ):
        artwork_key = id(artwork) if artwork is not None else None
        track_key = (title, artist, artwork_key)
        if track_key != (self.title, self.artist, self.artwork_key):
            self._set_waveform(artist, title)
            self.render_key = None
        self.title = title
        self.artist = artist
        self.artwork = artwork
        self.artwork_key = artwork_key
        self.position = max(0.0, float(position or 0.0))
        self.duration = max(0.0, float(duration or 0.0))
        self.remaining = max(0.0, float(remaining or 0.0))
        self.progress = min(1.0, max(0.0, float(progress or 0.0)))
        self.playing = bool(playing)
        if (isinstance(audio_levels, list) and len(audio_levels) == 12
                and all(isinstance(level, (int, float)) and not isinstance(level, bool)
                        and 0 <= level <= 1 for level in audio_levels)):
            self.audio_levels = [max(0.0, min(1.0, float(level))) for level in audio_levels]
        else:
            self.audio_levels = None
        self.colors = colors
        previous_lyrics = self.lyrics
        self.lyrics = list(lyrics or [])
        focus = max(0.0, float(lyric_focus or 0.0))
        # Snap on a new lyric set, a big seek or with animations off; otherwise glide.
        if (
            previous_lyrics != self.lyrics
            or abs(focus - self.lyric_focus) > 3
            or not self.owner.animations_enabled.get()
        ):
            self.lyric_focus = focus
            self.lyric_velocity = 0.0
        self.lyric_focus_target = focus
        render_key = (
            self.title, self.artist, self.artwork_key,
            self.playing, tuple(self.lyrics), tuple(sorted(self.colors.items())),
        )
        if render_key != self.render_key:
            self.render_key = render_key
            self._draw()
        else:
            self._update_wave_progress()
        self._start_lyric_motion()

    def _update_wave_progress(self):
        """Update the timeline without rebuilding the animated canvas bars."""
        active = int(len(self.wave_items) * self.progress)
        if active != self.wave_active_bars:
            for index, item in enumerate(self.wave_items):
                color = self.colors["accent"] if index < active else "#c6c6ca"
                self.canvas.itemconfigure(item, fill=color)
            self.wave_active_bars = active
        self.canvas.itemconfigure("wave_elapsed", text=format_timestamp(self.position))
        self.canvas.itemconfigure("wave_remaining", text=f"−{format_timestamp(self.remaining)}")

    def playback_unavailable(self):
        """Stop stale motion without discarding the last displayed track."""
        if not self.playing and self.audio_levels is None:
            return
        self.update_track(
            self.title, self.artist, self.artwork, self.position, self.duration,
            self.remaining, self.progress, False, self.colors, self.lyrics,
            self.lyric_focus_target, None,
        )

    def _prepare_images(self, width, height):
        self.image_size = (width, height)
        self.prepared_artwork_key = self.artwork_key
        if self.artwork is None:
            background = Image.new("RGB", (width, height), "#07080b")
            self.cover_photo = None
        else:
            source = self.artwork.convert("RGB")
            background = ImageOps.fit(source, (width, height))
            background = background.filter(ImageFilter.GaussianBlur(25))
            shade = Image.new("RGB", (width, height), "#030406")
            background = Image.blend(background, shade, 0.68)
            # Smooth darkening towards the bottom, where the progress bar and
            # controls sit. Replaces the old dotted (stippled) overlay.
            ramp = Image.linear_gradient("L").resize((width, height))
            deep = Image.blend(background, Image.new("RGB", (width, height)), 0.45)
            background = Image.composite(deep, background, ramp)
            # Keep the cover clearly above the waveform; the previous 62% height
            # made the image touch the progress bars on smaller screens.
            cover_size = max(220, min(int(width * 0.30), int(height * 0.44)))
            self.cover_photo = ImageTk.PhotoImage(
                self.owner.rounded_cover(self.artwork, cover_size, 28),
            )
        self.background_photo = ImageTk.PhotoImage(background)

    def _draw_soundcloud_mark(self, x, center_y, color):
        """Draw the compact SoundCloud waveform/cloud mark without an asset."""
        heights = (8, 13, 19, 24, 28, 24, 18)
        for index, bar_height in enumerate(heights):
            bar_x = x + index * 4
            self.canvas.create_rectangle(
                bar_x, center_y + 14 - bar_height,
                bar_x + 2, center_y + 14,
                fill=color, outline="",
            )
        cloud_x = x + 28
        self.canvas.create_oval(
            cloud_x, center_y - 12, cloud_x + 24, center_y + 12,
            fill=color, outline="",
        )
        self.canvas.create_oval(
            cloud_x + 14, center_y - 18, cloud_x + 43, center_y + 12,
            fill=color, outline="",
        )
        self.canvas.create_rectangle(
            cloud_x + 9, center_y - 1, cloud_x + 39, center_y + 12,
            fill=color, outline="",
        )

    # Lyric layout: spacing in pixels, and colours for the near and far lines.
    LYRIC_STEP = 52
    LYRIC_NEAR = "#d2d2d6"
    LYRIC_FAR = "#6e6e76"

    def _clear_lyric_items(self):
        self.canvas.delete("lyric")
        self.lyric_items = {}
        self.lyric_items_key = None

    def _draw_lyrics_panel(self, width, height, animate_lyrics):
        """Draw the lyric column. The line items persist across redraws and
        are moved by _lyric_tick, so the lines glide instead of rebuilding."""
        del animate_lyrics  # motion comes from the ticker, not from redraws
        if not self.lyrics:
            return
        self._lyrics_center_x = int(width * 0.77)
        self._lyrics_center_y = int(height * 0.47)
        self._lyrics_width = int(width * 0.36)
        panel_top = int(height * 0.23)
        self.canvas.create_text(
            self._lyrics_center_x, panel_top,
            text="LYRICS", anchor="center", fill="#ffffff",
            font=("Segoe UI", 12, "bold"),
        )
        self.canvas.create_line(
            int(width * 0.66), panel_top + 22,
            int(width * 0.88), panel_top + 22,
            fill="#ffffff", width=1,
        )
        key = (tuple(self.lyrics), width, height)
        if key != self.lyric_items_key:
            self.canvas.delete("lyric")
            self.lyric_items = {}
            self.lyric_items_key = key
            self.lyric_font_index = None
        self._place_lyrics()

    def _place_lyrics(self):
        if not self.lyrics or self.lyric_items_key is None:
            return
        focus = self.lyric_focus
        nearest = round(focus)
        # A long track may contain hundreds of lines. Only keep nearby
        # canvas items alive while the focus glides through the song.
        visible = set(range(max(0, nearest - 4), min(len(self.lyrics), nearest + 5)))
        for index in set(self.lyric_items) - visible:
            self.canvas.delete(self.lyric_items.pop(index))
        for index in sorted(visible - self.lyric_items.keys()):
            self.lyric_items[index] = self.canvas.create_text(
                self._lyrics_center_x, self._lyrics_center_y,
                text=self.lyrics[index][:64], anchor="center", fill=self.LYRIC_NEAR,
                width=self._lyrics_width, justify="center",
                font=("Segoe UI", 15), tags=("lyric",),
            )
            self.lyric_font_index = None
        accent = self.colors["accent"]
        if nearest != self.lyric_font_index:
            self.lyric_font_index = nearest
            for index, item in self.lyric_items.items():
                self.canvas.itemconfigure(
                    item,
                    font=(("Segoe UI Semibold", 22, "bold")
                          if index == nearest else ("Segoe UI", 15)),
                )
        for index, item in self.lyric_items.items():
            offset = index - focus
            distance = abs(offset)
            if distance <= 1:
                color = _mix_hex(self.LYRIC_NEAR, accent, 1 - distance)
            else:
                color = _mix_hex(
                    self.LYRIC_FAR, self.LYRIC_NEAR,
                    1 - min(1.0, (distance - 1) / 2),
                )
            self.canvas.coords(
                item, self._lyrics_center_x,
                self._lyrics_center_y + offset * self.LYRIC_STEP,
            )
            self.canvas.itemconfigure(item, fill=color)

    def _start_lyric_motion(self):
        if self.lyric_job is None:
            self._lyric_tick()

    # Spring tuning: about 1% overshoot and settles in roughly a third of a second.
    LYRIC_SPRING = 0.10
    LYRIC_DAMPING = 0.55

    def _lyric_tick(self):
        self.lyric_job = None
        try:
            gap = self.lyric_focus_target - self.lyric_focus
            if not self.owner.animations_enabled.get() or (
                abs(gap) < 0.002 and abs(self.lyric_velocity) < 0.002
            ):
                self.lyric_focus = self.lyric_focus_target
                self.lyric_velocity = 0.0
            else:
                self.lyric_velocity = (
                    self.lyric_velocity * self.LYRIC_DAMPING
                    + gap * self.LYRIC_SPRING
                )
                self.lyric_focus += self.lyric_velocity
            self._place_lyrics()
            if (
                self.lyric_focus != self.lyric_focus_target
                or self.lyric_velocity != 0.0
            ):
                self.lyric_job = self.window.after(16, self._lyric_tick)
        except self.tk.TclError:
            self.lyric_job = None

    def _draw(self, animate_lyrics=False):
        try:
            width = max(900, self.canvas.winfo_width())
            height = max(600, self.canvas.winfo_height())
            if (
                self.background_photo is None
                or self.image_size != (width, height)
                or self.prepared_artwork_key != self.artwork_key
            ):
                self._prepare_images(width, height)

            for item in self.canvas.find_all():
                if "lyric" not in self.canvas.gettags(item):
                    self.canvas.delete(item)
            self.canvas.create_image(
                0, 0, anchor="nw", image=self.background_photo,
            )

            margin = int(width * 0.075)
            logo_text = self.canvas.create_text(
                margin, 42, text="SOUNDCLOUD", anchor="w",
                fill="#ffffff", font=("Segoe UI", 18, "bold"),
            )
            logo_bounds = self.canvas.bbox(logo_text)
            mark_x = logo_bounds[2] + 12 if logo_bounds else margin + 178
            mark_y = (logo_bounds[1] + logo_bounds[3]) // 2 + 2 if logo_bounds else 44
            self._draw_soundcloud_mark(mark_x, mark_y, "#ffffff")
            self.canvas.create_text(
                margin, 70, text="LYRICS TV", anchor="w",
                fill="#ffffff", font=("Segoe UI", 8, "bold"),
            )
            self.canvas.create_text(
                width - 58, 42, text="×", tags=("close_control",),
                fill="#ffffff", font=("Segoe UI Light", 25),
            )
            self.canvas.tag_bind(
                "close_control", "<Button-1>", lambda _event: self.close(),
            )

            has_lyrics = bool(self.lyrics)
            if not has_lyrics:
                self._clear_lyric_items()
            left_width = int(width * 0.47)
            title_y = int(height * 0.29)
            cover_size = self.cover_photo.width() if self.cover_photo is not None else 0
            if has_lyrics:
                cover_x = margin
                cover_y = int(height * 0.16)
                if self.cover_photo is not None:
                    self.canvas.create_image(
                        cover_x, cover_y, anchor="nw", image=self.cover_photo,
                    )
                title_x = cover_x + cover_size + 26 if self.cover_photo is not None else margin
                title_width = int(width * (0.22 if self.cover_photo is not None else 0.48))
                self.canvas.create_text(
                    title_x, title_y, text=self.title[:38], anchor="w",
                    fill="#ffffff", width=title_width, justify="left",
                    font=("Segoe UI Semibold", 25, "bold"),
                )
                self.canvas.create_text(
                    title_x, title_y + 64, text=self.artist[:38], anchor="w",
                    fill="#d4d4d8", width=int(width * 0.22),
                    font=("Segoe UI", 14),
                )
                self.canvas.create_text(
                    title_x, title_y + 108, text="♪  MOST SZÓL",
                    anchor="w", fill=self.colors["accent"],
                    font=("Segoe UI", 9, "bold"),
                )
                self._draw_lyrics_panel(width, height, animate_lyrics)
            else:
                self.canvas.create_text(
                    margin, title_y, text=self.title[:70], anchor="w",
                    fill="#ffffff", width=left_width, justify="left",
                    font=("Segoe UI Semibold", 32, "bold"),
                )
                self.canvas.create_text(
                    margin, title_y + 58, text=self.artist[:70], anchor="w",
                    fill="#d4d4d8", width=left_width,
                    font=("Segoe UI", 17),
                )
                self.canvas.create_text(
                    margin, title_y + 106, text="♪  MOST SZÓL",
                    anchor="w", fill=self.colors["accent"],
                    font=("Segoe UI", 9, "bold"),
                )
                if self.cover_photo is not None:
                    cover_x = int(width * 0.62)
                    cover_y = int(height * 0.16)
                    self.canvas.create_image(
                        cover_x, cover_y, anchor="nw", image=self.cover_photo,
                    )

            wave_left = margin
            wave_right = int(width * 0.56)
            wave_y = int(height * 0.76)
            wave_height = max(34, int(height * 0.075))
            bar_step = max(1, (wave_right - wave_left) // len(self.waveform))
            bar_width = max(2, min(5, bar_step - 1))
            active_bars = int(len(self.waveform) * self.progress)
            self.wave_items = []
            self.wave_active_bars = active_bars
            self.wave_geometry = (wave_left, wave_y, wave_height, bar_step, bar_width)
            for index, value in enumerate(self.waveform):
                x = wave_left + index * bar_step
                bar_height = max(4, int(wave_height * value))
                color = self.colors["accent"] if index < active_bars else "#c6c6ca"
                self.wave_items.append(self.canvas.create_rectangle(
                    x, wave_y - bar_height // 2,
                    x + bar_width, wave_y + bar_height // 2,
                    fill=color, outline="",
                ))
            self.canvas.create_text(
                wave_left, wave_y + 42, text=format_timestamp(self.position),
                anchor="w", fill="#ffffff", font=("Segoe UI", 10, "bold"), tags=("wave_elapsed",),
            )
            self.canvas.create_text(
                wave_right, wave_y + 42,
                text=f"−{format_timestamp(self.remaining)}", anchor="e",
                fill="#d0d0d0", font=("Segoe UI", 10), tags=("wave_remaining",),
            )

            control_y = int(height * 0.88)
            center_x = int(width * 0.31)
            self.canvas.create_text(
                center_x - 120, control_y, text="↶", fill="#ffffff",
                font=("Segoe UI", 21),
            )
            self.canvas.create_oval(
                center_x - 34, control_y - 34,
                center_x + 34, control_y + 34,
                fill="#ffffff", outline="", tags=("play_control",),
            )
            self.canvas.create_text(
                center_x, control_y,
                text="Ⅱ" if self.playing else "▶",
                fill="#111216", font=("Segoe UI", 18, "bold"),
                tags=("play_control",),
            )
            self.canvas.create_text(
                center_x + 120, control_y, text="↷", fill="#ffffff",
                font=("Segoe UI", 21),
            )
            self.canvas.tag_bind(
                "play_control", "<Button-1>",
                lambda _event: toggle_media_playback(),
            )
            self.canvas.create_text(
                width - margin, height - 34,
                text="ESC  bezárás   ·   SPACE  lejátszás / szünet",
                anchor="e", fill="#a6a6aa", font=("Segoe UI", 9),
            )
            self.window.bind("<space>", lambda _event: toggle_media_playback())
            # Keep the lyric lines above the dimming layer drawn earlier.
            self.canvas.tag_raise("lyric")
        except self.tk.TclError:
            pass


class FloatingLyricsOverlay:
    """Borderless, draggable always-on-top lyrics mini player."""

    TRANSPARENT_KEY = "#ff00ff"

    def __init__(self, owner, colors, transparent=False):
        self.owner = owner
        self.tk = owner.tk
        self.colors = colors
        self.transparent = bool(transparent)
        self.expanded = False
        self.title = owner.title
        self.artist = owner.artist
        self.remaining = 0.0
        self.lyrics = []
        self.active_slot = 0
        self.progress = 0.0
        self.progress_target = 0.0
        self.progress_job = None
        self.lyric_animation_jobs = []
        self.artwork_key = None
        self.last_render_key = None
        self.cover_photo = None
        self.drag_origin = None
        self.dragged = False
        self.window = self.tk.Toplevel(owner.root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.geometry("390x88+120+180")
        self.canvas = self.tk.Canvas(
            self.window, width=390, height=88,
            bg=self.TRANSPARENT_KEY if self.transparent else colors["background"],
            highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self._apply_transparency()
        self.window.bind("<Escape>", self.restore_main_window)
        self.window.bind("<Enter>", lambda _event: self._set_opacity(1.0))
        self.window.bind("<Leave>", lambda _event: self._set_opacity(0.94))
        self.canvas.bind("<ButtonPress-1>", self._begin_drag)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._end_drag)
        self.canvas.bind("<Button-3>", self._toggle_transparency_from_overlay)
        self.window.focus_force()
        self._draw()

    def _set_opacity(self, value):
        if self.transparent:
            return
        try:
            self.window.attributes("-alpha", value)
        except Exception:
            pass

    def _apply_transparency(self):
        try:
            self.window.configure(bg=self.TRANSPARENT_KEY)
            self.canvas.configure(bg=self.TRANSPARENT_KEY)
            self.window.attributes("-transparentcolor", self.TRANSPARENT_KEY)
            self._transparent_key_available = True
        except Exception:
            self._transparent_key_available = False
            self.window.configure(bg=self.colors["background"])
            self.canvas.configure(bg=self.colors["background"])

    def set_transparent(self, value):
        self.transparent = bool(value)
        self._apply_transparency()
        self._draw()

    def update_track(self, title, artist, artwork, remaining, lyrics,
                     active_slot, colors, progress):
        artwork_key = id(artwork) if artwork is not None else None
        palette_key = tuple(sorted(colors.items()))
        # Preserve empty timed lines so active_slot still refers to the same
        # timestamp after an instrumental break. A wholly empty set still
        # collapses the overlay and cannot be expanded.
        lyrics = [str(line) for line in (lyrics or [])]
        has_lyrics = any(line.strip() for line in lyrics)
        if not has_lyrics:
            lyrics = []
        render_key = (
            title, artist, int(remaining), lyrics, active_slot, artwork_key,
            palette_key, self.expanded if has_lyrics else False,
            self.transparent,
        )
        changed_lyrics = lyrics != self.lyrics or active_slot != self.active_slot
        needs_draw = render_key != self.last_render_key
        self.last_render_key = render_key
        old_artwork_key = self.artwork_key
        self.title = title
        self.artist = artist
        self.remaining = max(0.0, remaining)
        self.lyrics = lyrics
        self.active_slot = active_slot
        self.colors = colors
        if not has_lyrics:
            self.expanded = False
            for job in self.lyric_animation_jobs:
                try:
                    self.window.after_cancel(job)
                except Exception:
                    pass
            self.lyric_animation_jobs.clear()
        self.progress_target = min(1.0, max(0.0, progress))
        self.artwork_key = artwork_key
        if artwork_key != old_artwork_key:
            self.cover_photo = (
                ImageTk.PhotoImage(self.owner.rounded_cover(artwork, 54, 14))
                if artwork is not None else None
            )
        self._apply_transparency()
        if needs_draw:
            self._draw(animate_lyrics=changed_lyrics)
        self._animate_progress()

    def _rounded_rectangle(self, x1, y1, x2, y2, radius, fill):
        points = []
        for center_x, center_y, start in (
            (x2 - radius, y1 + radius, -90),
            (x2 - radius, y2 - radius, 0),
            (x1 + radius, y2 - radius, 90),
            (x1 + radius, y1 + radius, 180),
        ):
            for step in range(7):
                angle = math.radians(start + step * 90 / 6)
                points.append((
                    center_x + radius * math.cos(angle),
                    center_y + radius * math.sin(angle),
                ))
        flat = [coordinate for point in points for coordinate in point]
        self.canvas.create_polygon(
            *flat, smooth=True, splinesteps=12, fill=fill, outline="",
        )

    def _text(self, x, y, text, fill, font, anchor="w", width=None):
        options = dict(text=text, font=font, anchor=anchor)
        if width is not None:
            options["width"] = width
        if self.transparent:
            self.canvas.create_text(
                x + 1, y + 2, fill="#000000", **options,
            )
            self.canvas.create_text(x, y, fill=fill, **options)
        else:
            self.canvas.create_text(x, y, fill=fill, **options)

    def _draw(self, animate_lyrics=False):
        animate_lyrics = animate_lyrics and self.owner.animations_enabled.get()
        width = 430 if self.expanded else 390
        height = 276 if self.expanded else 88
        try:
            x, y = self.window.winfo_x(), self.window.winfo_y()
            self.window.geometry(f"{width}x{height}+{x}+{y}")
            self.canvas.configure(
                width=width, height=height,
                bg=(self.TRANSPARENT_KEY if self._transparent_key_available
                    else self.colors["background"]),
            )
            self.canvas.delete("all")
            for job in self.lyric_animation_jobs:
                try:
                    self.window.after_cancel(job)
                except Exception:
                    pass
            self.lyric_animation_jobs.clear()
            if not self.transparent:
                self._rounded_rectangle(
                    4, 4, width - 1, height - 1, 23, "#08090d",
                )
                self._rounded_rectangle(
                    1, 1, width - 4, height - 5, 22, self.colors["panel"],
                )
            if self.cover_photo is not None:
                self.canvas.create_image(18, 17, image=self.cover_photo, anchor="nw")
            else:
                self._text(
                    45, 43, "♪", self.colors["accent"],
                    ("Segoe UI", 23, "bold"), anchor="center",
                )
            self._text(
                84, 31, self.title[:42], self.colors["accent"],
                ("Segoe UI Semibold", 12, "bold"),
            )
            self._text(
                84, 55, self.artist[:42], self.colors["muted"],
                ("Segoe UI", 9),
            )
            if not self.lyrics:
                self._text(
                    84, 72, "NINCS DALSZÖVEG", self.colors["muted"],
                    ("Segoe UI", 7, "bold"),
                )
            self._text(
                width - 18, 44, f"−{format_timestamp(self.remaining)}",
                self.colors["foreground"], ("Segoe UI", 9, "bold"), anchor="e",
            )
            if self.lyrics:
                self._text(
                    width - 18, 20, "⌃" if self.expanded else "⌄",
                    self.colors["muted"], ("Segoe UI", 10, "bold"), anchor="e",
                )
            self.progress_bg = self.canvas.create_rectangle(
                20, height - 5, width - 20, height - 2,
                fill=self._progress_track_color(), outline="",
            )
            self.progress_fill = self.canvas.create_rectangle(
                20, height - 5, 20, height - 2,
                fill=self.colors["accent"], outline="",
            )
            self._animate_progress()
            if self.expanded:
                if not self.transparent:
                    self.canvas.create_line(
                        20, 84, width - 20, 84,
                        fill=self.colors["muted"], width=1,
                    )
                center_y = 168
                for slot, line in enumerate(self.lyrics[:5]):
                    active = slot == self.active_slot
                    target_y = center_y + (slot - 2) * 29
                    start_y = target_y + (18 if animate_lyrics else 0)
                    item = self.canvas.create_text(
                        width / 2, start_y, text=line,
                        fill=(self.colors["accent"] if active
                              else self.colors["foreground"] if self.transparent
                              else self.colors["muted"]),
                        font=(("Segoe UI Semibold", 14, "bold") if active
                              else ("Segoe UI", 10)),
                        anchor="center", width=width - 48,
                    )
                    if animate_lyrics:
                        self._animate_lyric_item(item, start_y, target_y)
        except Exception:
            pass

    def _progress_track_color(self):
        if self.transparent:
            try:
                accent = tuple(int(self.colors["accent"][i:i+2], 16) for i in (1, 3, 5))
                background = tuple(int(self.colors["background"][i:i+2], 16) for i in (1, 3, 5))
                return "#" + "".join(f"{round(a * .28 + b * .72):02x}" for a, b in zip(accent, background))
            except Exception:
                return self.colors["muted"]
        return self.colors["muted"]

    def _animate_progress(self):
        if self.progress_job is not None:
            return
        def frame():
            self.progress_job = None
            try:
                width = 430 if self.expanded else 390
                self.progress += (self.progress_target - self.progress) * 0.22
                if abs(self.progress_target - self.progress) < 0.003:
                    self.progress = self.progress_target
                self.canvas.coords(
                    self.progress_fill, 20, (276 if self.expanded else 88) - 5,
                    20 + (width - 40) * self.progress,
                    (276 if self.expanded else 88) - 2,
                )
                if abs(self.progress_target - self.progress) >= 0.003:
                    self.progress_job = self.window.after(16, frame)
            except Exception:
                self.progress_job = None
        frame()

    def _animate_lyric_item(self, item, start_y, target_y, frame=0):
        t = min(1.0, (frame + 1) / 10)
        eased = 1 - (1 - t) ** 3
        y = start_y + (target_y - start_y) * eased
        try:
            self.canvas.coords(item, 215, y)
            if t < 1:
                self.lyric_animation_jobs.append(
                    self.window.after(
                        16, lambda: self._animate_lyric_item(
                            item, start_y, target_y, frame + 1,
                        ),
                    )
                )
        except Exception:
            pass

    def _begin_drag(self, event):
        self.drag_origin = (
            event.x_root, event.y_root,
            self.window.winfo_x(), self.window.winfo_y(),
        )
        self.dragged = False
        self.window.focus_force()

    def _drag(self, event):
        if self.drag_origin is None:
            return
        start_x, start_y, window_x, window_y = self.drag_origin
        dx, dy = event.x_root - start_x, event.y_root - start_y
        if abs(dx) + abs(dy) > 5:
            self.dragged = True
        self.window.geometry(f"+{window_x + dx}+{window_y + dy}")

    def _end_drag(self, _event):
        if not self.dragged and self.lyrics:
            self._toggle_expanded()
        self.drag_origin = None

    def _toggle_expanded(self):
        if not self.lyrics:
            self.expanded = False
            return
        self.expanded = not self.expanded
        self.last_render_key = None
        self._draw()

    def _toggle_transparency_from_overlay(self, _event=None):
        self.owner.floating_transparent.set(not self.transparent)
        self.owner._toggle_floating_transparency()
        return "break"

    def restore_main_window(self, _event=None):
        try:
            self.window.destroy()
        except Exception:
            pass
        self.owner.overlay = None
        self.owner.root.deiconify()
        self.owner.root.lift()
        self.owner.root.focus_force()
        return "break"


def _acquire_single_instance():
    """Keep old lyric overlays from surviving beside a second app window."""
    global _LYRICS_INSTANCE_MUTEX
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = (
            ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p,
        )
        create_mutex.restype = ctypes.c_void_p
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (ctypes.c_void_p,)
        close_handle.restype = ctypes.c_bool
        ctypes.set_last_error(0)
        handle = create_mutex(None, False, "Local\\SoundCloudRPC.Lyrics.v1")
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            close_handle(handle)
            return False
        _LYRICS_INSTANCE_MUTEX = handle

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
        )
        enum_windows = user32.EnumWindows
        enum_windows.argtypes = (callback_type, ctypes.c_void_p)
        enum_windows.restype = ctypes.c_bool
        get_text_length = user32.GetWindowTextLengthW
        get_text_length.argtypes = (ctypes.c_void_p,)
        get_text_length.restype = ctypes.c_int
        get_text = user32.GetWindowTextW
        get_text.argtypes = (
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int,
        )
        get_text.restype = ctypes.c_int
        get_class_name = user32.GetClassNameW
        get_class_name.argtypes = (
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int,
        )
        get_class_name.restype = ctypes.c_int
        post_message = user32.PostMessageW
        post_message.argtypes = (
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t,
        )
        post_message.restype = ctypes.c_bool
        closed_windows = []

        def close_previous_window(hwnd, _lparam):
            # Only ever close our own Tk windows; a browser or other app whose
            # tab title happens to contain the phrase must be left alone.
            class_name = ctypes.create_unicode_buffer(64)
            get_class_name(hwnd, class_name, len(class_name))
            if class_name.value != "TkTopLevel":
                return True
            length = get_text_length(hwnd)
            if length <= 0:
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            get_text(hwnd, title, len(title))
            if "soundcloud lyrics" in title.value.casefold():
                if post_message(hwnd, 0x0010, 0, 0):  # WM_CLOSE
                    closed_windows.append(hwnd)
            return True

        enum_windows(callback_type(close_previous_window), None)
        if closed_windows:
            time.sleep(0.25)
        return True
    except Exception as error:
        print(f"Lyrics egy példány ellenőrzése nem sikerült: {error}")
        return True


def main():
    set_windows_app_identity()
    if not _acquire_single_instance():
        return
    if len(sys.argv) >= 3:
        target_artist = sys.argv[1]
        target_title = sys.argv[2]
    elif sys.platform.startswith("linux"):
        # Show a visible waiting window even before the first track arrives.
        import tkinter as tk
        waiting = tk.Tk()
        waiting.title("SoundCloud Lyrics")
        waiting.geometry("480x180")
        waiting.configure(bg="#101218")
        tk.Label(waiting, text="SoundCloud Lyrics", bg="#101218", fg="#ffffff", font=("Arial", 20, "bold")).pack(pady=(32, 12))
        tk.Label(waiting, text="Várakozás a SoundCloud lejátszására…", bg="#101218", fg="#a8b8ce", font=("Arial", 11)).pack()
        found = []
        def poll_waiting():
            current = get_current_song()
            if current and current.get("artist") and current.get("title"):
                found.append((str(current["artist"]).strip(), str(current["title"]).strip()))
                waiting.destroy()
            else:
                waiting.after(1000, poll_waiting)
        waiting.after(200, poll_waiting)
        waiting.mainloop()
        if not found:
            return
        target_artist, target_title = found[0]
    else:
        print("🔎 SoundCloud szám keresése...")
        while True:
            current = get_current_song()
            if current:
                target_artist = str(current.get("artist", "")).strip()
                target_title = str(current.get("title", "")).strip()
                if target_artist and target_title:
                    break
            time.sleep(1)

    LyricsWindow(target_artist, target_title).run()


if __name__ == "__main__":

    try:
        main()

    except KeyboardInterrupt:
        print(
            "\n👋 Lyrics leállítva."
        )
