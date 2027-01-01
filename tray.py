from __future__ import annotations

import threading
import sys
from typing import Callable, Optional

import pystray
from PIL import Image, ImageDraw
if sys.platform == "win32":
    from pystray import _win32 as _pystray_win32
    from pystray._util import win32 as _win32

from models import Song


def _create_window_without_message_filter(self, atom):
    """Create the tray window without the restricted message-filter call."""
    return _win32.CreateWindowEx(
        0,
        atom,
        None,
        _win32.WS_POPUP,
        0,
        0,
        0,
        0,
        0,
        None,
        _win32.GetModuleHandle(None),
        None,
    )


# Some Windows configurations deny ChangeWindowMessageFilterEx even though
# the tray window itself can be created and used normally.
if sys.platform == "win32":
    _pystray_win32.Icon._create_window = _create_window_without_message_filter


class SoundCloudTray:
    """System tray controls, optionally visible without active playback."""

    def __init__(self, on_click: Callable[[Song], None], on_exit: Optional[Callable[[], None]] = None) -> None:
        self._on_click = on_click
        self._on_exit = on_exit
        self._song: Optional[Song] = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._available = False
        self._menu_song_available: Optional[bool] = None
        self._icon = pystray.Icon(
            "soundcloud-rpc",
            self._create_image(),
            "SoundCloud RPC",
            menu=pystray.Menu(
                pystray.MenuItem(
                    "Lyrics megnyitása",
                    self._handle_click,
                    default=True,
                    enabled=lambda _item: self._song is not None,
                ),
                pystray.MenuItem("Kilépés", self._handle_exit, visible=lambda _item: self._on_exit is not None),
            ),
        )
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name="SoundCloudTray",
        )
        self._thread.start()
        self._ready.wait(timeout=3)

    def update(self, song: Optional[Song], always_visible: bool = False) -> None:
        with self._lock:
            self._song = song

        if not self._ready.is_set() or not self._available:
            return

        # Some tray backends cache menus, including dynamic enabled states.
        song_available = song is not None
        if self._menu_song_available != song_available:
            self._icon.update_menu()
            self._menu_song_available = song_available

        if not always_visible and (song is None or not song.playing):
            self._icon.visible = False
            return

        self._icon.title = (
            f"{song.artist} - {song.title}"[:127] if song else "SoundCloud RPC · Várakozás"
        )
        self._icon.visible = True

    def hide(self) -> None:
        self.update(None)

    def _run(self) -> None:
        def on_ready(_icon):
            self._available = True
            self._ready.set()

        try:
            self._icon.run(setup=on_ready)
        except Exception as error:
            print(f"Tray icon cannot start: {error}")
        finally:
            self._available = False
            self._ready.set()

    def _handle_click(self, _icon, _item) -> None:
        with self._lock:
            song = self._song
        if song:
            self._on_click(song)

    def _handle_exit(self, _icon, _item) -> None:
        if self._on_exit:
            self._on_exit()
        self._icon.stop()

    @staticmethod
    def _create_image() -> Image.Image:
        # Render larger and downsample for clean edges on small panel icons.
        image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse((16, 16, 240, 240), fill=(255, 85, 0, 255))
        draw.ellipse((52, 104, 168, 200), fill="white")
        draw.ellipse((108, 72, 204, 200), fill="white")
        draw.rectangle((52, 152, 204, 200), fill="white")
        return image.resize((64, 64), Image.Resampling.LANCZOS)
