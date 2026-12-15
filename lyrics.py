import re
import difflib
import base64
from bisect import bisect_right
import colorsys
from concurrent.futures import ThreadPoolExecutor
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

# PyInstaller windowed builds have no console streams.  Keep startup logging
# harmless when Lyrics.exe is launched without command-line arguments.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name, None) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk

from artwork import fetch_best_cover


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
}


def _lyrics_cache_path():
    cache_root = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()))
    return cache_root / "SoundCloudRPC" / "lyrics-cache.json"


def _settings_path():
    return _lyrics_cache_path().with_name("settings.json")


def load_settings():
    try:
        stored = json.loads(_settings_path().read_text(encoding="utf-8"))
        return {**_SETTINGS_DEFAULTS, **{
            key: bool(stored.get(key, default))
            for key, default in _SETTINGS_DEFAULTS.items()
        }}
    except (OSError, ValueError, TypeError):
        return dict(_SETTINGS_DEFAULTS)


def save_settings(settings):
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")


def set_startup_shortcut(enabled):
    startup = Path(os.environ.get("APPDATA", "")) / (
        "Microsoft/Windows/Start Menu/Programs/Startup"
    )
    shortcut = startup / "SoundCloudRPC.lnk"
    if not enabled:
        shortcut.unlink(missing_ok=True)
        return
    if getattr(sys, "frozen", False):
        target = Path(sys.executable).resolve().with_name("SoundCloud.exe")
        if not target.exists():
            target = Path(sys.executable).resolve()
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
    cache_root = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()))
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
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mark_lyrics_cache_pending(artist, title):
    with _CACHE_LOCK:
        cache = _read_lyrics_cache()
        cache[_lyrics_cache_key(artist, title)] = {
            "artist": artist,
            "title": title,
            "status": "pending",
            "updated": time.time(),
        }
        _write_lyrics_cache(cache)


def save_lyrics_cache(artist, title, result):
    with _CACHE_LOCK:
        cache = _read_lyrics_cache()
        cache[_lyrics_cache_key(artist, title)] = {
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
    with _CACHE_LOCK:
        cache = _read_lyrics_cache()
        if cache.pop(_lyrics_cache_key(artist, title), None) is not None:
            _write_lyrics_cache(cache)


def _write_lyrics_cache(cache):
    path = _lyrics_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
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


# ---------------------------------------------------------
# Lyrics kiírás
# ---------------------------------------------------------

def print_plain_lyrics(
    lyrics,
    artist,
    title,
):
    print()
    print("━" * 60)
    print(f"🎵 {artist} - {title}")
    print("━" * 60)
    print()

    lines = lyrics.splitlines()

    for line in lines:
        current = get_current_song()

        if current is None:
            print(
                "⏹️ A SoundCloud kapcsolat megszakadt."
            )
            return False

        current_artist = str(
            current.get("artist", "")
        ).strip()

        current_title = str(
            current.get("title", "")
        ).strip()

        if (
            current_artist.lower() != artist.lower()
            or current_title.lower() != title.lower()
        ):
            print()
            print("⏹️ Másik szám indult.")
            return False

        print(line)

        time.sleep(LINE_DELAY)

    return True


def show_plain_lyrics_window(lyrics, artist, title, duration_hint=None):
    """Dalszövegablak olyan találathoz, amelyhez nincs időzített soradat."""
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title(f"{title} · Lyrics")
    root.geometry("720x560")
    root.minsize(440, 360)
    root.configure(bg="#121212")
    set_soundcloud_window_icon(root)

    brand = tk.Frame(root, bg="#121212")
    brand.pack(fill="x", padx=26, pady=(22, 8))
    tk.Label(
        brand, text="SOUNDCLOUD", bg="#121212", fg="#ff5500",
        font=("Segoe UI", 10, "bold"), anchor="w",
    ).pack(side="left")
    status_label = tk.Label(
        brand, text="●  Csatlakozás…", bg="#121212", fg="#9b9b9b",
        font=("Segoe UI", 9),
    )
    status_label.pack(side="right")
    tk.Label(
        root, text=title, bg="#121212", fg="#f4f4f4",
        font=("Segoe UI Semibold", 19), anchor="w", wraplength=660,
    ).pack(fill="x", padx=26)
    tk.Label(
        root, text=artist, bg="#121212", fg="#9b9b9b",
        font=("Segoe UI", 11), anchor="w",
    ).pack(fill="x", padx=26, pady=(3, 18))

    body = tk.Frame(root, bg="#1d1d1d")
    body.pack(fill="both", expand=True, padx=26, pady=(0, 14))
    scrollbar = ttk.Scrollbar(body)
    scrollbar.pack(side="right", fill="y")
    text = tk.Text(
        body, wrap="word", yscrollcommand=scrollbar.set,
        bg="#1d1d1d", fg="#eeeeee", insertbackground="#ff5500",
        selectbackground="#ff5500", relief="flat", borderwidth=0,
        padx=20, pady=18, font=("Segoe UI", 12), spacing1=3, spacing3=8,
    )
    text.pack(side="left", fill="both", expand=True)
    scrollbar.config(command=text.yview)
    text.insert("1.0", lyrics)
    text.config(state="disabled")

    progress = tk.Canvas(root, height=8, bg="#333333", highlightthickness=0)
    progress.pack(fill="x", padx=26)
    fill = progress.create_rectangle(0, 0, 0, 8, fill="#ff5500", outline="")
    progress_state = {"ratio": 0.0, "target": 0.0, "job": None}
    footer = tk.Frame(root, bg="#121212")
    footer.pack(fill="x", padx=26, pady=(8, 20))
    elapsed = tk.Label(footer, text="00:00", bg="#121212", fg="#f4f4f4",
                       font=("Segoe UI", 10, "bold"))
    elapsed.pack(side="left")
    remaining = tk.Label(footer, text="−00:00", bg="#121212", fg="#9b9b9b",
                         font=("Segoe UI", 10))
    remaining.pack(side="right")
    play_button = tk.Button(
        footer, text="Ⅱ  Pause", command=toggle_media_playback,
        bg="#ff5500", fg="white", activebackground="#e64d00",
        activeforeground="white", relief="flat", borderwidth=0,
        padx=14, pady=6, font=("Segoe UI", 9, "bold"), cursor="hand2",
    )
    play_button.pack(side="right", padx=18)
    play_button.bind("<Enter>", lambda _event: play_button.config(bg="#ff6b22"))
    play_button.bind("<Leave>", lambda _event: play_button.config(bg="#ff5500"))

    def stamp(value):
        return format_timestamp(value)

    def update_progress():
        current = get_current_song()
        if current is None:
            status_label.config(text="●  Várakozás a lejátszóra", fg="#9b9b9b")
        elif (str(current.get("artist", "")).strip().lower() != artist.lower()
              or str(current.get("title", "")).strip().lower() != title.lower()):
            status_label.config(text="●  Másik szám szól", fg="#9b9b9b")
            root.after(1200, root.destroy)
            return
        else:
            try:
                position = max(0.0, float(current.get("position", 0.0)))
            except (TypeError, ValueError):
                position = 0.0
            try:
                duration = max(0.0, float(current.get("duration", 0.0)))
            except (TypeError, ValueError):
                duration = 0.0
            if not (duration > 0 and duration < position) and duration <= position + 0.5 and duration_hint:
                try:
                    duration = max(duration, float(duration_hint))
                except (TypeError, ValueError):
                    pass
            playing = bool(current.get("playing", False))
            status_label.config(
                text="●  LEJÁTSZÁS" if playing else "●  SZÜNETELTETVE",
                fg="#ff5500" if playing else "#9b9b9b",
            )
            position, remaining_seconds, ratio = timeline_values(position, duration)
            elapsed.config(text=stamp(position))
            remaining.config(text=f"−{stamp(remaining_seconds)}")
            play_button.config(text="Ⅱ  Pause" if playing else "▶  Play")
            animate_progress_bar(root, progress, fill, progress_state, ratio)
        root.after(200, update_progress)

    update_progress()
    root.mainloop()
    return False


def set_soundcloud_window_icon(root):
    """A Lyrics ablak és a tálca azonos SoundCloud ikont használjon."""
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((1, 1, 63, 63), fill=(255, 85, 0, 255))
    draw.ellipse((13, 26, 42, 50), fill="white")
    draw.ellipse((27, 18, 51, 50), fill="white")
    draw.rectangle((13, 38, 51, 50), fill="white")
    icon_path = Path(tempfile.gettempdir()) / "soundcloud_rpc_tray.ico"
    image.save(icon_path, format="ICO", sizes=[(32, 32)])
    try:
        root.iconbitmap(str(icon_path))
        root.iconbitmap(default=str(icon_path))
    except Exception:
        pass


def show_message_window(title, message):
    """Keresési eredményt jelez a lyrics UI-ban konzolablak nélkül."""
    import tkinter as tk

    root = tk.Tk()
    root.title(f"{title} · SoundCloud Lyrics")
    root.geometry("480x220")
    root.minsize(420, 200)
    root.configure(bg="#121212")
    set_soundcloud_window_icon(root)

    tk.Label(
        root, text="SOUNDCLOUD", bg="#121212", fg="#ff5500",
        font=("Segoe UI", 10, "bold"),
    ).pack(pady=(28, 18))
    tk.Label(
        root, text=title, bg="#121212", fg="#f4f4f4",
        font=("Segoe UI Semibold", 18), wraplength=420,
    ).pack(pady=(0, 8))
    tk.Label(
        root, text=message, bg="#121212", fg="#9b9b9b",
        font=("Segoe UI", 11), wraplength=420,
    ).pack()
    root.mainloop()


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


def format_progress(position, duration, width=28):
    """Folyamatjelző formázása a lyrics ablak alsó sorához."""
    position = max(0.0, float(position or 0.0))
    duration = max(0.0, float(duration or 0.0))

    if duration > 0:
        progress = min(1.0, position / duration)
        filled = int(progress * width)
    else:
        filled = 0

    bar = "=" * filled + " " * (width - filled)

    def timestamp(seconds):
        return format_timestamp(seconds)

    return f"[{bar}] {timestamp(position)} / {timestamp(duration)}"


def print_progress(position, duration):
    """A konzol aktuális alsó sorának frissítése görgetés nélkül."""
    print(
        format_progress(position, duration),
        end="\r",
        flush=True,
    )


def toggle_media_playback():
    """Send the Windows media Play/Pause key to the active media session."""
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


def animate_progress_bar(root, canvas, item, state, target):
    """Simítva követi a lejátszás helyét, és együtt méreteződik az ablakkal."""
    state["target"] = min(1.0, max(0.0, target))
    if state.get("job") is not None:
        return

    def frame():
        width = max(0, canvas.winfo_width())
        current = state.get("ratio", 0.0)
        difference = state["target"] - current
        current = state["target"] if abs(difference) < 0.002 else current + difference * 0.28
        state["ratio"] = current
        canvas.coords(item, 0, 0, width * current, 8)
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


def print_synced_lyrics(lyrics, artist, title, duration_hint=None):
    """A dalszöveget a bridge-ből kapott aktuális pozícióhoz igazítja."""
    lines = parse_synced_lyrics(lyrics)

    if not lines:
        return show_plain_lyrics_window(lyrics, artist, title, duration_hint)

    timestamps = [timestamp for timestamp, _text in lines]
    lyric_texts = [text for _timestamp, text in lines]
    return show_synced_lyrics_window(
        lyric_texts,
        timestamps,
        artist,
        title,
        duration_hint,
    )


def show_synced_lyrics_window(
    lyric_lines, timestamps, artist, title, duration_hint=None,
):
    """Megjeleníti és pozícióhoz szinkronizálja a Tkinter dalszövegablakot."""
    import tkinter as tk

    background = "#121212"
    panel = "#1d1d1d"
    foreground = "#f4f4f4"
    muted = "#9b9b9b"
    orange = "#ff5500"

    root = tk.Tk()
    root.title(f"{title} · SoundCloud Lyrics")
    root.geometry("760x540")
    root.minsize(480, 400)
    root.configure(bg=background)
    set_soundcloud_window_icon(root)

    outer = tk.Frame(root, bg=background, padx=28, pady=24)
    outer.pack(fill="both", expand=True)

    brand = tk.Frame(outer, bg=background)
    brand.pack(fill="x")
    tk.Label(
        brand, text="SOUNDCLOUD", bg=background, fg=orange,
        font=("Segoe UI", 10, "bold"),
    ).pack(side="left")
    status_label = tk.Label(
        brand, text="●  Csatlakozás…", bg=background, fg=muted,
        font=("Segoe UI", 10),
    )
    status_label.pack(side="right")

    tk.Label(
        outer, text=title, bg=background, fg=foreground,
        font=("Segoe UI Semibold", 19), anchor="w",
        wraplength=700, justify="left",
    ).pack(fill="x", pady=(18, 2))
    tk.Label(
        outer, text=artist, bg=background, fg=muted,
        font=("Segoe UI", 11), anchor="w",
    ).pack(fill="x")

    lyrics_panel = tk.Frame(outer, bg=panel, padx=24, pady=18)
    lyrics_panel.pack(fill="both", expand=True, pady=(22, 18))
    lyric_canvas = tk.Canvas(lyrics_panel, bg=panel, highlightthickness=0, bd=0)
    lyric_canvas.pack(fill="both", expand=True)
    lyric_items = [
        lyric_canvas.create_text(
            0, 0, text="", fill=muted, font=("Segoe UI", 12),
            justify="center", anchor="center", width=620,
        )
        for _ in range(5)
    ]

    progress_canvas = tk.Canvas(
        outer, height=8, bg="#333333", highlightthickness=0,
    )
    progress_canvas.pack(fill="x")
    progress_fill = progress_canvas.create_rectangle(
        0, 0, 0, 8, fill=orange, outline="",
    )
    progress_state = {"ratio": 0.0, "target": 0.0, "job": None}

    times = tk.Frame(outer, bg=background)
    times.pack(fill="x", pady=(9, 0))
    elapsed_label = tk.Label(
        times, text="00:00", bg=background, fg=foreground,
        font=("Segoe UI", 10, "bold"),
    )
    elapsed_label.pack(side="left")
    state_label = tk.Label(
        times, text="SYNCED LYRICS", bg=background, fg=muted,
        font=("Segoe UI", 9),
    )
    state_label.pack(side="left", expand=True)
    remaining_label = tk.Label(
        times, text="−00:00", bg=background, fg=muted,
        font=("Segoe UI", 10),
    )
    remaining_label.pack(side="right")
    play_button = tk.Button(
        times, text="Ⅱ  Pause", command=toggle_media_playback,
        bg=orange, fg="white", activebackground="#e64d00",
        activeforeground="white", relief="flat", borderwidth=0,
        padx=14, pady=6, font=("Segoe UI", 9, "bold"), cursor="hand2",
    )
    play_button.pack(side="right", padx=16)
    play_button.bind("<Enter>", lambda _event: play_button.config(bg="#ff6b22"))
    play_button.bind("<Leave>", lambda _event: play_button.config(bg=orange))

    last_index = None
    lyric_animation_jobs = []

    def fmt_time(value):
        return format_timestamp(value)

    def resize_progress(_event=None):
        width = progress_canvas.winfo_width()
        if width > 1:
            progress_canvas.coords(
                progress_fill, 0, 0, width * progress_state["ratio"], 8,
            )

    progress_canvas.bind("<Configure>", resize_progress)

    def draw_lyric_window(active_index, *, animate=False, direction=1):
        for job in lyric_animation_jobs:
            try:
                root.after_cancel(job)
            except Exception:
                pass
        lyric_animation_jobs.clear()

        height = max(1, lyric_canvas.winfo_height())
        width = max(100, lyric_canvas.winfo_width() - 40)
        animate = animate and height >= 120 and width >= 160
        row_height = height / 6
        first_index = max(0, min(active_index, len(lyric_lines) - 1) - 2)

        for slot, item in enumerate(lyric_items):
            line_index = first_index + slot
            active = line_index == active_index
            text = lyric_lines[line_index] if line_index < len(lyric_lines) else ""
            target_color = orange if active else muted
            start_color = panel if animate else target_color
            lyric_canvas.itemconfigure(
                item,
                text=text,
                fill=start_color,
                font=("Segoe UI Semibold", 17, "bold") if active else ("Segoe UI", 12),
                width=width,
            )
            target_y = row_height * (slot + 1)
            if animate:
                offset = min(48, 18 + abs(direction) * 10)
                start_y = target_y + (offset if direction >= 0 else -offset)
                lyric_canvas.coords(item, lyric_canvas.winfo_width() / 2, start_y)
                delay = (4 - slot) * 24

                def start_motion(
                    item=item,
                    y=start_y,
                    target=target_y,
                    from_color=start_color,
                    to_color=target_color,
                ):
                    def frame(step=0):
                        progress = min(1.0, step / 12)
                        eased = 1 - (1 - progress) ** 3
                        y_now = y + (target - y) * eased
                        from_rgb = tuple(
                            int(from_color[i:i + 2], 16) for i in (1, 3, 5)
                        )
                        to_rgb = tuple(
                            int(to_color[i:i + 2], 16) for i in (1, 3, 5)
                        )
                        color = "#" + "".join(
                            f"{round(a + (b - a) * eased):02x}"
                            for a, b in zip(from_rgb, to_rgb)
                        )
                        lyric_canvas.itemconfigure(item, fill=color)
                        lyric_canvas.coords(
                            item, lyric_canvas.winfo_width() / 2, y_now,
                        )
                        if progress < 1:
                            lyric_animation_jobs.append(
                                root.after(16, lambda: frame(step + 1))
                            )
                    frame()

                lyric_animation_jobs.append(root.after(delay, start_motion))
            else:
                lyric_canvas.coords(
                    item, lyric_canvas.winfo_width() / 2, target_y,
                )

    lyric_canvas.bind(
        "<Configure>",
        lambda _event: draw_lyric_window(
            last_index if last_index is not None else -1,
        ),
    )

    def update_ui():
        nonlocal last_index

        current = get_current_song()
        if current is None:
            status_label.config(text="●  Várakozás a lejátszóra", fg=muted)
            root.after(300, update_ui)
            return

        current_artist = str(current.get("artist", "")).strip()
        current_title = str(current.get("title", "")).strip()
        if (current_artist.lower() != artist.lower()
                or current_title.lower() != title.lower()):
            status_label.config(text="●  Másik szám szól", fg=muted)
            root.after(1200, root.destroy)
            return

        try:
            position = max(0.0, float(current.get("position", 0.0)))
        except (TypeError, ValueError):
            position = 0.0
        try:
            duration = max(0.0, float(current.get("duration", 0.0)))
        except (TypeError, ValueError):
            duration = 0.0

        try:
            metadata_duration = max(0.0, float(duration_hint or 0.0))
        except (TypeError, ValueError):
            metadata_duration = 0.0
        lyric_duration = timestamps[-1] + 1.0 if timestamps else 0.0
        if duration > 0 and duration < position:
            # Treat this SoundCloud value as remaining time in timeline_values().
            pass
        elif duration <= position + 0.5 or duration < lyric_duration - 1.0:
            duration = max(duration, metadata_duration, lyric_duration)

        is_playing = bool(current.get("playing", False))
        lyric_time = max(0.0, position + SYNC_LEAD_SECONDS)
        active_index = bisect_right(timestamps, lyric_time) - 1

        if active_index != last_index:
            direction = 1 if last_index is None or active_index >= last_index else -1
            should_animate = last_index is not None
            last_index = active_index
            draw_lyric_window(
                active_index,
                animate=should_animate,
                direction=direction,
            )

        if is_playing:
            status_label.config(text="●  LEJÁTSZÁS", fg=orange)
            state_label.config(text="SYNCED LYRICS", fg=muted)
        else:
            status_label.config(text="●  SZÜNETELTETVE", fg=muted)
            state_label.config(text="SYNCED LYRICS", fg=muted)

        position, remaining_seconds, ratio = timeline_values(position, duration)
        elapsed_label.config(text=fmt_time(position))
        remaining_label.config(text=f"−{fmt_time(remaining_seconds)}")
        play_button.config(text="Ⅱ  Pause" if is_playing else "▶  Play")
        animate_progress_bar(
            root, progress_canvas, progress_fill, progress_state, ratio,
        )
        root.after(180, update_ui)

    update_ui()
    root.mainloop()
    return False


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
        self.settings_open = False
        self.settings_animation_job = None
        self.overlay = None
        self.fullscreen_view = None
        self.closed = False
        self.mode = "loading"
        self.current_lyrics_result = None
        self.is_playing = False
        self.lyrics_service_unavailable = False
        self.status_message_job = None
        self.track_workers = ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="LyricsTrack",
        )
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
                    background = tuple(round(v * 0.17) for v in chosen)
                    panel = tuple(round(v * 0.28 + 7) for v in chosen)
            except Exception:
                pass

        def hex_color(rgb):
            return "#%02x%02x%02x" % rgb

        return {
            "background": hex_color(background),
            "panel": hex_color(panel),
            "accent": hex_color(accent),
            "accent_text": "#17191f" if sum(accent) > 500 else "#ffffff",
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
                bg=c["panel"], fg=c["accent"],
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
                bg=c["panel"], fg=c["accent"],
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
        self.settings_body = tk.Frame(
            self.settings_panel, bg=c["panel"], padx=16, pady=10,
        )
        self.settings_body.pack(fill="x")
        tk.Label(
            self.settings_body, text="BEÁLLÍTÁSOK", bg=c["panel"],
            fg=c["accent"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        self.setting_rows = []
        self._add_setting_row(
            self.settings_body, "Windowszal indulás",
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
            self.settings_body, "Átlátszó lebegő miniablak",
            "Csak a borító és az árnyékos szöveg látszik.",
            self.floating_transparent, self._toggle_floating_transparency,
        )
        self._add_setting_row(
            self.settings_body, "Finom animációk",
            "Sorváltáskor és a kezelőfelületen animációkat használ.",
            self.animations_enabled, self._toggle_animations,
        )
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
        self.startup_setting.trace_add("write", self._refresh_setting_checks)

        self.header = tk.Frame(self.outer, bg=c["background"])
        self.header.pack(fill="x", pady=(20, 16))
        self.cover_label = tk.Label(
            self.header, bg=c["background"], width=0, height=0,
            padx=0, pady=0, font=("Segoe UI", 28),
        )
        self.cover_label.pack(side="left", padx=(0, 18))
        self.text_frame = tk.Frame(self.header, bg=c["background"])
        self.text_frame.pack(side="left", fill="x", expand=True)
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

        self.content = tk.Frame(self.outer, bg=c["panel"], padx=20, pady=16)
        self.content.pack(fill="both", expand=True, pady=(0, 18))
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
            self.outer, height=8, bg="#303030", highlightthickness=0,
        )
        self.progress_canvas.pack(fill="x")
        self.progress_fill = self.progress_canvas.create_rectangle(
            0, 0, 0, 8, fill=c["accent"], outline="",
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
        hover = self.colors["accent"] if not primary else "#ffffff"
        hover_fg = self.colors["accent_text"] if not primary else self.colors["background"]
        button.bind(
            "<Enter>", lambda _event: button.configure(
                bg=hover, fg=hover_fg,
            ),
        )
        button.bind(
            "<Leave>", lambda _event: button.configure(
                bg=normal, fg=foreground,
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
        playback = "LEJÁTSZÁS" if self.is_playing else "SZÜNETELTETVE"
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

    def _persist_settings(self, *_args):
        self.settings["keep_open"] = self.keep_open.get()
        self.settings["media_controls"] = self.media_controls.get()
        self.settings["floating_transparent"] = self.floating_transparent.get()
        self.settings["animations"] = self.animations_enabled.get()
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
            highlightthickness=0, cursor="hand2",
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
        target = self.settings_body.winfo_reqheight() if self.settings_open else 0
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

    def _toggle_startup(self):
        try:
            set_startup_shortcut(self.startup_setting.get())
            self.settings["launch_at_login"] = self.startup_setting.get()
            save_settings(self.settings)
        except Exception:
            self.startup_setting.set(not self.startup_setting.get())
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

    def _toggle_animations(self):
        self._persist_settings()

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
        self.progress_canvas.coords(self.progress_fill, 0, 0, 0, 8)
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
        self._apply_palette(self.palette_for_image(cached_artwork))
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
                    if result is None and force_refresh and cached_lyrics is not None:
                        # Keep a known good result if the live lookup is down.
                        result = cached_lyrics
                        _LRCLIB_STATE.unavailable = False
                    save_lyrics_cache(artist, title, result)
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

    def _drain_results(self):
        if self.closed:
            return
        try:
            while True:
                request_id, kind, result, palette = self.result_queue.get_nowait()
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
                            self._apply_palette(palette)
                    self._set_cover_image()
                    if self.mode == "empty":
                        self._display_lyrics(None)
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
        self.controls.configure(bg=palette["background"])
        self.content.configure(bg=palette["panel"])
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
        self.progress_canvas.configure(bg=palette["panel"])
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
        self.settings_body.configure(bg=palette["panel"])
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
                self.last_line = None
                self.lyric_canvas.pack(fill="both", expand=True)
                self._render_current_line(0, animate=False)
                self._refresh_status()
                self.duration_hint = result.get("duration")
                self._set_action_buttons(True)
                return

        if result and result.get("plain"):
            self.mode = "plain"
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
        first_index = max(
            0, min(active_index, len(self.lyric_lines) - 1) - 2,
        )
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
                font=("Segoe UI Semibold", 17, "bold") if active else ("Segoe UI", 12),
                width=width - 36,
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
        if getattr(self, "mode", None) == "synced" and self.last_line is not None:
            self._render_current_line(self.last_line)

    def _resize_progress(self, _event=None):
        width = self.progress_canvas.winfo_width()
        if width > 1:
            self.progress_canvas.coords(
                self.progress_fill, 0, 0,
                width * self.progress_state["ratio"], 8,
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
        if current:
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
                self.progress_state, ratio,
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
                fullscreen_active_slot = 0
                if self.mode == "synced" and self.lyric_lines:
                    active = self.last_line if self.last_line is not None else 0
                    start = max(0, min(active - 2, len(self.lyric_lines) - 5))
                    fullscreen_lines = self.lyric_lines[start:start + 5]
                    fullscreen_active_slot = max(0, active - start)
                elif self.mode == "plain":
                    fullscreen_lines = self.plain_text.get(
                        "1.0", "end-1c",
                    ).splitlines()[:5]
                self.fullscreen_view.update_track(
                    self.title, self.artist, self.artwork,
                    position, duration, remaining, ratio, playing,
                    self.colors, fullscreen_lines, fullscreen_active_slot,
                )

    @staticmethod
    def _format_time(value):
        return format_timestamp(value)

    def run(self):
        self.root.mainloop()


class FullscreenLyricsView:
    """SoundCloud TV-inspired fullscreen player with a cinematic backdrop."""

    def __init__(self, owner):
        self.owner = owner
        self.tk = owner.tk
        self.window = self.tk.Toplevel(owner.root)
        self.window.configure(bg="#050608")
        self.window.attributes("-topmost", True)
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
        self.active_lyric_slot = 0
        self.artwork_key = None
        self.background_photo = None
        self.cover_photo = None
        self.image_size = None
        self.prepared_artwork_key = None
        self.render_key = None
        self.waveform = []
        self.lyric_animation_jobs = []
        self._set_waveform(self.artist, self.title)
        self.update_track(
            owner.title, owner.artist, owner.artwork,
            0.0, 0.0, 0.0, 0.0, False, owner.colors, [], 0,
        )
        self.window.focus_force()

    def close(self):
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
        seed = int(hashlib.sha256(
            f"{artist}\n{title}".encode("utf-8"),
        ).hexdigest()[:8], 16)
        self.waveform = [
            0.22 + ((seed >> (index % 24)) & 31) / 48
            for index in range(72)
        ]

    def update_track(
        self, title, artist, artwork, position, duration, remaining,
        progress, playing, colors, lyrics, active_lyric_slot,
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
        self.colors = colors
        previous_lyrics = self.lyrics
        previous_active_slot = self.active_lyric_slot
        self.lyrics = list(lyrics or [])
        self.active_lyric_slot = max(0, int(active_lyric_slot or 0))
        lyrics_changed = (
            previous_lyrics != self.lyrics
            or previous_active_slot != self.active_lyric_slot
        )
        render_key = (
            self.title, self.artist, self.artwork_key,
            round(self.progress, 3), self.playing,
            tuple(self.lyrics), self.active_lyric_slot,
        )
        if render_key != self.render_key:
            self.render_key = render_key
            self._draw(
                animate_lyrics=(
                    lyrics_changed
                    and bool(self.lyrics)
                    and self.owner.animations_enabled.get()
                ),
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

    def _animate_lyric_item(self, item, start_y, target_y, color, frame=0):
        progress = min(1.0, (frame + 1) / 12)
        eased = 1 - (1 - progress) ** 3
        y = start_y + (target_y - start_y) * eased
        try:
            self.canvas.coords(item, self._lyrics_center_x, y)
            self.canvas.itemconfigure(item, fill=color)
            if progress < 1:
                self.lyric_animation_jobs.append(
                    self.window.after(
                        16,
                        lambda: self._animate_lyric_item(
                            item, start_y, target_y, color, frame + 1,
                        ),
                    )
                )
        except self.tk.TclError:
            pass

    def _draw_lyrics_panel(self, width, height, animate_lyrics):
        if not self.lyrics:
            return
        self._lyrics_center_x = int(width * 0.77)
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
        center_y = int(height * 0.47)
        for slot, line in enumerate(self.lyrics[:5]):
            active = slot == self.active_lyric_slot
            target_y = center_y + (slot - 2) * 48
            color = self.colors["accent"] if active else "#d2d2d6"
            font = (
                ("Segoe UI Semibold", 22, "bold")
                if active else ("Segoe UI", 15)
            )
            start_y = target_y - 22 if animate_lyrics else target_y
            item = self.canvas.create_text(
                self._lyrics_center_x, start_y, text=line[:64],
                anchor="center", fill=color, width=int(width * 0.36),
                justify="center", font=font,
            )
            if animate_lyrics:
                self._animate_lyric_item(
                    item, start_y, target_y, color,
                )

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

            for job in self.lyric_animation_jobs:
                try:
                    self.window.after_cancel(job)
                except Exception:
                    pass
            self.lyric_animation_jobs.clear()
            self.canvas.delete("all")
            self.canvas.create_image(
                0, 0, anchor="nw", image=self.background_photo,
            )
            self.canvas.create_rectangle(
                0, 0, width, height, fill="#050609", stipple="gray25",
                outline="",
            )

            margin = int(width * 0.075)
            self.canvas.create_text(
                margin, 42, text="SOUNDCLOUD", anchor="w",
                fill="#ffffff", font=("Segoe UI", 18, "bold"),
            )
            self._draw_soundcloud_mark(margin + 178, 30, "#ffffff")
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
            left_width = int(width * 0.47)
            title_y = int(height * 0.29)
            cover_size = self.cover_photo.width() if self.cover_photo is not None else 0
            if has_lyrics and self.cover_photo is not None:
                cover_x = margin
                cover_y = int(height * 0.16)
                self.canvas.create_rectangle(
                    cover_x - 8, cover_y - 8,
                    cover_x + cover_size + 8, cover_y + cover_size + 8,
                    fill="#000000", outline="",
                )
                self.canvas.create_image(
                    cover_x, cover_y, anchor="nw", image=self.cover_photo,
                )
                title_x = cover_x + cover_size + 26
                self.canvas.create_text(
                    title_x, title_y, text=self.title[:38], anchor="w",
                    fill="#ffffff", width=int(width * 0.22), justify="left",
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
                    self.canvas.create_rectangle(
                        cover_x - 8, cover_y - 8,
                        cover_x + cover_size + 8, cover_y + cover_size + 8,
                        fill="#000000", outline="",
                    )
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
            for index, value in enumerate(self.waveform):
                x = wave_left + index * bar_step
                bar_height = max(4, int(wave_height * value))
                color = self.colors["accent"] if index < active_bars else "#c6c6ca"
                self.canvas.create_rectangle(
                    x, wave_y - bar_height // 2,
                    x + bar_width, wave_y + bar_height // 2,
                    fill=color, outline="",
                )
            self.canvas.create_text(
                wave_left, wave_y + 42, text=format_timestamp(self.position),
                anchor="w", fill="#ffffff", font=("Segoe UI", 10, "bold"),
            )
            self.canvas.create_text(
                wave_right, wave_y + 42,
                text=f"−{format_timestamp(self.remaining)}", anchor="e",
                fill="#d0d0d0", font=("Segoe UI", 10),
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
        except Exception:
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
        lyrics = [str(line) for line in (lyrics or []) if str(line).strip()]
        has_lyrics = bool(lyrics)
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
                bg=self.TRANSPARENT_KEY,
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
        post_message = user32.PostMessageW
        post_message.argtypes = (
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t,
        )
        post_message.restype = ctypes.c_bool
        closed_windows = []

        def close_previous_window(hwnd, _lparam):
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
    if not _acquire_single_instance():
        return
    if len(sys.argv) >= 3:
        target_artist = sys.argv[1]
        target_title = sys.argv[2]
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

