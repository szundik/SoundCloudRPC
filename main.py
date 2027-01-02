import os
import sys

if sys.platform == "win32":
    import truststore
    truststore.inject_into_ssl()

# PyInstaller windowed builds do not provide console streams.  Keep the
# diagnostic prints harmless so the tray application can continue starting.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name, None) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

# Windowed PyInstaller builds may still expose a cp1252-backed stream.
# Keep decorative Unicode log prefixes from terminating startup on Windows.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="backslashreplace")
        except (OSError, ValueError):
            pass

from bridge_server import BridgeStartError, get_current_song_data, start_bridge_server
from bridge_probe import probe_bridge
import asyncio
import time
import threading
import traceback

from discord_rpc import discord_rpc
from media import get_current_song
from models import Song
from notifier import notify
from notifier import open_lyrics
from tray import SoundCloudTray
from lyrics import (
    get_lyrics,
    _LRCLIB_STATE,
    clear_pending_lyrics_cache,
    load_lyrics_cache,
    load_settings,
    mark_lyrics_cache_pending,
    save_artwork_cache,
    save_lyrics_cache,
)


POLL_INTERVAL = 1.0
PRESENCE_REFRESH_SECONDS = 30.0
NOTIFICATION_ARTWORK_WAIT_SECONDS = 2.5
NOTIFICATION_ARTWORK_POLL_SECONDS = 0.2


def should_refresh_presence(state, previous, now, last_success, retry_after):
    """Refresh on change or periodically, while backing off failed attempts."""
    return now >= retry_after and (
        state != previous or now - last_success >= PRESENCE_REFRESH_SECONDS
    )


async def send_notification(song: Song) -> None:
    """Briefly wait for cover art without blocking playback updates."""
    try:
        if song.cover_path is None:
            deadline = time.monotonic() + NOTIFICATION_ARTWORK_WAIT_SECONDS
            while True:
                snapshot = get_current_song_data(max_age_seconds=10)
                if snapshot is None:
                    return
                title = str(snapshot.get("title", "")).strip()
                artist = str(snapshot.get("artist", "")).strip() or "Unknown artist"
                if (title, artist) != song.id():
                    return
                if not str(snapshot.get("artwork", "")).strip():
                    break
                current = await get_current_song()
                if current is None or current.id() != song.id():
                    return
                if current.cover_path is not None:
                    song = current
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(NOTIFICATION_ARTWORK_POLL_SECONDS, remaining))
        # A user can disable notifications while cover art is still loading.
        if load_settings()["notifications"]:
            await asyncio.to_thread(notify, song)
    except Exception as error:
        print(f"⚠️ Értesítési hiba: {error}")


async def prefetch_lyrics(song: Song) -> None:
    """A számváltás után háttérben megkeresi és helyben cache-eli a lyrics-et."""
    try:
        def fetch_and_cache():
            result = get_lyrics(song.artist, song.title, False)
            if result is not None or not getattr(_LRCLIB_STATE, "unavailable", False):
                save_lyrics_cache(song.artist, song.title, result)
            else:
                clear_pending_lyrics_cache(song.artist, song.title)
            return result

        result = await asyncio.to_thread(fetch_and_cache)
        state = "előtöltve" if result else "nem található"
        print(f"🎤 Lyrics {state}: {song.display_name}")
    except Exception as error:
        clear_pending_lyrics_cache(song.artist, song.title)
        print(f"⚠️ Lyrics előtöltési hiba: {error}")


def report_bridge_start_error() -> None:
    message = "A SoundCloud RPC helyi hídja nem indítható. Ellenőrizd, hogy a 8765-ös portot használja-e másik alkalmazás."
    print(message)
    root = None
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("SoundCloud RPC", message, parent=root)
    except Exception:
        pass
    finally:
        if root is not None:
            root.destroy()


async def main() -> None:
    try:
        server = start_bridge_server()
    except BridgeStartError:
        # A previous compatible instance already owns the bridge and Discord
        # presence. Exit quietly without starting a competing tray process.
        try:
            existing = probe_bridge() == "bridge"
        except OSError:
            existing = False
        if not existing:
            report_bridge_start_error()
        return
    print("🎵 SoundCloud RPC elindult...")
    print("🔎 Várakozás Firefox médiára...\n")

    last_song_id: tuple[str, str] | None = None
    last_presence_state: tuple[str, str, bool, str] | None = None
    last_cached_artwork_song: tuple[str, str] | None = None
    had_media = False
    next_presence_attempt = 0.0
    last_presence_success = 0.0

    # Megtartjuk a háttérben futó notification taskokat.
    notification_tasks: set[asyncio.Task] = set()
    lyrics_tasks: set[asyncio.Task] = set()
    exit_requested = threading.Event()
    tray = SoundCloudTray(open_lyrics, on_exit=exit_requested.set)

    try:
        # Első Discord-csatlakozási kísérlet.
        await discord_rpc.connect()
        while not exit_requested.is_set():
            try:
                song = await get_current_song()
                # The lyrics UI writes this shared setting; pick up changes
                # while the bridge is running, including when playback is idle.
                settings = load_settings()
                tray.update(song, always_visible=settings["tray_always_visible"])

                # Nincs aktív média.
                if song is None:
                    if had_media:
                        print("⏹️ Nincs aktív média, Discord RPC törölve.")
                        await discord_rpc.clear()
                        had_media = False
                        last_presence_state = None

                    await asyncio.sleep(POLL_INTERVAL)
                    continue

                had_media = True
                song_id = song.id()

                # Ebben a play/pause állapot is benne van,
                # ezért pause esetén is frissül a Discord.
                presence_state = (
                    song.title,
                    song.artist,
                    song.playing,
                    song.album,
                )

                # Csak valóban új számnál küldünk Windows értesítést.
                if song_id != last_song_id:
                    print(f"🎵 Új szám: {song.display_name}")

                    cached, _cached_result = load_lyrics_cache(
                        song.artist,
                        song.title,
                    )
                    if not cached and mark_lyrics_cache_pending(song.artist, song.title):
                        lyrics_task = asyncio.create_task(prefetch_lyrics(song))
                        lyrics_tasks.add(lyrics_task)
                        lyrics_task.add_done_callback(lyrics_tasks.discard)

                    if settings.get("notifications", True):
                        task = asyncio.create_task(send_notification(song))
                        notification_tasks.add(task)
                        task.add_done_callback(notification_tasks.discard)

                    last_song_id = song_id

                if song.cover_path and song_id != last_cached_artwork_song:
                    await asyncio.to_thread(
                        save_artwork_cache, song.artist, song.title, song.cover_path,
                    )
                    last_cached_artwork_song = song_id

                # Új számnál vagy play/pause váltásnál frissítjük a Discordot.
                now = time.monotonic()
                if should_refresh_presence(
                    presence_state, last_presence_state, now,
                    last_presence_success, next_presence_attempt,
                ):
                    status = "▶️ Playing" if song.playing else "⏸️ Paused"

                    print(f"🎮 Discord: {status}")
                    if await discord_rpc.update(song):
                        last_presence_state = presence_state
                        last_presence_success = time.monotonic()
                        next_presence_attempt = 0.0
                    else:
                        next_presence_attempt = time.monotonic() + 10.0

                await asyncio.sleep(POLL_INTERVAL)

            except asyncio.CancelledError:
                raise

            except Exception:
                print("❌ Hiba történt a fő ciklusban:")
                traceback.print_exc()
                await asyncio.sleep(2)

    finally:
        print("\n🧹 Discord RPC törlése...")

        try:
            await discord_rpc.clear()
        except Exception as error:
            print(f"⚠️ RPC törlési hiba: {error}")
        finally:
            try:
                # Shutdown waits only for the server loop's short poll interval.
                # Keep cleanup on the owning thread, away from Tk objects.
                server.shutdown()
            finally:
                server.server_close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n👋 SoundCloud RPC leállítva.")
