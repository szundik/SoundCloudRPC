from pathlib import Path
import subprocess
import sys
import shutil

if sys.platform == "win32":
    from win11toast import toast

from models import Song


def open_lyrics(song: Song) -> None:
    try:
        if getattr(sys, "frozen", False):
            # Support both a combined folder and sibling PyInstaller folders.
            base_dir = Path(sys.executable).resolve().parent
            candidates = (
                base_dir / "Lyrics.exe",
                base_dir.parent / "Lyrics" / "Lyrics.exe",
            )
            lyrics_exe = next((path for path in candidates if path.is_file()), candidates[0])
        else:
            # PyCharmból futtatva
            lyrics_exe = (
                Path(__file__).resolve().parent
                / "lyrics.py"
            )

        if not lyrics_exe.exists():
            print(
                f"❌ Lyrics program nem található: "
                f"{lyrics_exe}"
            )
            return

        if getattr(sys, "frozen", False):
            command = [
                str(lyrics_exe),
                song.artist,
                song.title,
            ]
        else:
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            interpreter = pythonw if sys.platform == "win32" and pythonw.exists() else Path(sys.executable)
            command = [
                str(interpreter),
                str(lyrics_exe),
                song.artist,
                song.title,
            ]

        subprocess.Popen(
            command,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        print("🎤 Lyrics ablak elindítva.")

    except Exception as error:
        print(
            f"❌ Lyrics indítási hiba: {error}"
        )


def notify(song: Song) -> None:
    try:
        message = song.title

        if song.artist:
            message = (
                f"{song.artist}\n"
                f"{song.title}"
            )

        image_path = None

        if song.cover_path:
            cover = Path(song.cover_path)

            if cover.exists():
                image_path = str(cover)

        if sys.platform == "win32":
            toast(
                "🎵 Now Playing", message, image=image_path, duration="short",
                on_click=lambda *_: open_lyrics(song),
            )
        elif shutil.which("notify-send"):
            command = ["notify-send", "--app-name=SoundCloud RPC", "--hint=string:desktop-entry:soundcloud-rpc", "Now Playing", message]
            if image_path:
                command.extend(["--icon", image_path])
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    except Exception as error:
        print(
            f"❌ Értesítési hiba: {error}"
        )
