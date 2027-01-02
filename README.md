<div align="center">

# SoundCloud RPC

**Your SoundCloud listening session, on your desktop and in Discord.**

Show what you're playing, follow along with lyrics, and keep your music close in a compact floating window.

[Features](#features) · [Getting started](#getting-started) · [Troubleshooting](#troubleshooting)

</div>

## Features

- **Discord Rich Presence** shows the current track and playback state.
- **Lyrics** display timed lines when available, with plain text as a fallback. Lyrics are provided by [LRCLIB](https://lrclib.net/).
- **Fullscreen view** puts the cover and lyrics in a larger layout.
- **Floating window** keeps the current track close while you use other apps.
- **Notifications and tray controls** provide quick access on Windows.
- **Firefox bridge** sends the current SoundCloud track to the desktop app over a local connection.

Lyrics availability depends on the track and the lyrics service. Playback data is exchanged locally on `127.0.0.1:8765`.

## Getting started

The primary desktop target is Windows. You'll need Python, Firefox, the SoundCloud RPC Bridge extension, and the dependencies in `requirements.txt`. Discord needs to be running for Rich Presence. Experimental Linux instructions are below.

1. Install the Python dependencies in a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```

2. In Firefox, open **Add-ons and themes**, select the gear icon, choose **Install Add-on From File**, and select `firefox-extension/soundcloud-rpc-bridge-1.0.9-signed.xpi`.
3. Run `python main.py`, open SoundCloud in Firefox, and play a track.
4. Open lyrics from the app's tray menu or a track notification. The lyrics window can also be started with `python lyrics.py "artist" "title"`.

For a Windows PyInstaller build, keep the generated `AppSoundCloud` and `Lyrics` folders side by side, including each folder's `_internal` directory. Start `AppSoundCloud/AppSoundCloud.exe` for the bridge and tray app.

### Linux (experimental)

Install Python 3, its virtual environment and Tk packages, an X11-compatible tray environment, `notify-send` for notifications, and `playerctl` for playback control. Package names vary by distribution. `zenity` enables graphical installation messages.

Extract the release archive and open **Install SoundCloud RPC** in the extracted folder for the graphical installer. Your file manager may ask you to trust or run the launcher. Python 3 and Tk are required to show the wizard. Alternatively, run `bash install-linux.sh` from that folder. The installer creates a virtual environment in `~/.local/share/soundcloud-rpc` (or `$XDG_DATA_HOME/soundcloud-rpc`) and adds an application-menu entry. When updating an existing installation, it first copies it to a sibling `soundcloud-rpc-backup-*` directory. The signed Firefox extension is downloaded and verified, with a verified bundled copy as an offline fallback. Install it from the installed `firefox-extension` directory as described above; Firefox still asks for confirmation. Restart the old bridge after updating. If Firefox asks to enable DRM for a protected track, enable DRM in Firefox and allow its media component to install; this is a Firefox setting, not a SoundCloud RPC setting.

Alternatively, run from source: create a virtual environment using `python3 -m venv .venv`, activate it with `source .venv/bin/activate`, install dependencies with `python -m pip install -r requirements.txt`, and run `python main.py`.

The source version supports autostart through the desktop's autostart directory. Linux automated checks run under a virtual X display. Desktop behavior, notification actions, and Wayland support still need testing on a real Linux session.

## Controls

Use the settings button in the lyrics window for display options and actions. `F5` retries the lyrics search, `F11` opens fullscreen, and `Ctrl+C` or `Ctrl+S` copies or saves available lyrics.

The optional **Always show tray icon** setting keeps the tray menu and its Quit action available during pauses or while waiting for a track. The bridge picks up changes without restarting.

Use **Értesítés új számnál** in settings to enable or disable track notifications. The bridge applies this preference without restarting.

Use **Színek a borító alapján** to choose artwork-derived colours or the consistent default palette across the player views.

On Windows, the installed Lyrics app checks for newer stable GitHub releases at startup. You can turn this off or check manually in settings. If a release has an installer with a GitHub SHA-256 digest, the app offers to download, verify, and launch it after confirmation; otherwise it offers the official release page. Preview releases are not installed automatically. The installer recognizes existing installations and keeps personal settings.

The fullscreen waveform can animate during playback. When a compatible bridge and browser extension provide live aggregate audio levels, its bars respond to those levels; otherwise it uses a decorative animation. The level meter is local-only, does not use a microphone or record audio, and is unavailable when Firefox blocks capture of DRM-protected media, and can also be unavailable due to other browser restrictions. The bundled signed 1.0.9 extension provides the level meter when Firefox permits capture. The waveform animation can be disabled in settings.

## Troubleshooting

- **No track appears:** make sure the Firefox extension is active on SoundCloud and the desktop app is running.
- **Discord status is missing:** open Discord and allow a moment for the app to reconnect.
- **Lyrics are missing:** try the search again from settings. Some tracks do not have lyrics available through LRCLIB.
- **The app cannot connect:** check whether another application is already using local port `8765`.
- **A second bridge does not start:** the existing SoundCloud bridge remains in charge. If an unrelated program owns port `8765`, the app reports the conflict instead of starting a nonfunctional copy.

## Development checks

Run the playback and caching regression checks from the project directory with `python -m unittest discover -s tests -v`. The checks use a temporary cache and do not require a SoundCloud session.

## Project layout

`main.py` runs the desktop bridge and Discord integration. `lyrics.py` provides the lyrics interface. `bridge_server.py` receives playback information from the Firefox extension.

`firefox-extension/` contains the bridge extension and its privacy notice. The desktop app can send track details to Discord and search LRCLIB for lyrics. It caches lyrics and cover artwork locally.

### Install the signed Firefox extension

Open Firefox → Add-ons and themes → gear icon → Install Add-on From File, then select `firefox-extension/soundcloud-rpc-bridge-1.0.9-signed.xpi` from the installed application folder. Approve the Firefox prompt. The 1.0.9 extension is self-distributed; updates are not automatic unless an update service is configured.
