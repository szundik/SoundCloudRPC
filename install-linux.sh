#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/soundcloud-rpc"
APPLICATIONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

message() {
    if command -v zenity >/dev/null 2>&1 && [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
        zenity --info --title="SoundCloud RPC" --text="$1" 2>/dev/null || true
    else
        printf '%s\n' "$1"
    fi
}
trap 'message "A telepítés nem sikerült. Ellenőrizd a terminálban látható hibát."' ERR

if [[ -e "$INSTALL_DIR" ]]; then
    message "A SoundCloud RPC már telepítve van itt: $INSTALL_DIR. A meglévő telepítést nem módosítottuk."
    exit 1
fi
python3 -c 'import tkinter, venv' || { message "A Python Tk és venv csomagokra szükség van."; exit 1; }
if [[ ! -f "$SOURCE_DIR/firefox-extension/soundcloud-rpc-bridge-1.0.5-signed.xpi" ]]; then
    message "A Mozilla által aláírt Firefox-bővítmény hiányzik. Töltsd le a SoundCloudRPC-Linux-Installer.zip csomagot a GitHub release Assets részéből."
    exit 1
fi
mkdir -p "$INSTALL_DIR" "$APPLICATIONS_DIR"
for file in artwork.py bridge_server.py discord_rpc.py lyrics.py main.py media.py models.py notifier.py tray.py requirements.txt; do
    cp -- "$SOURCE_DIR/$file" "$INSTALL_DIR/$file"
done
cp -R -- "$SOURCE_DIR/firefox-extension" "$INSTALL_DIR/firefox-extension"
cp -- "$SOURCE_DIR/launch-linux.sh" "$INSTALL_DIR/launch-linux.sh"
chmod +x "$INSTALL_DIR/launch-linux.sh"
python3 -m venv "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/python" -m pip install -r "$INSTALL_DIR/requirements.txt"

python3 - "$INSTALL_DIR" "$APPLICATIONS_DIR" <<'PY'
from pathlib import Path
import sys
base, applications = map(Path, sys.argv[1:])
def quote(value):
    return '"' + str(value).replace('%', '%%').replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$') + '"'
entry = '[Desktop Entry]\nType=Application\nName=SoundCloud RPC\nComment=SoundCloud lyrics and Discord presence\nExec={}\nTerminal=false\nCategories=AudioVideo;Audio;\n'.format(quote(base / 'launch-linux.sh'))
(applications / 'soundcloud-rpc.desktop').write_text(entry, encoding='utf-8')
PY
message "A SoundCloud RPC települt. Indítsd el az alkalmazásmenüből. Firefoxban a Bővítmények és témák oldalon válaszd a fogaskerék > Kiegészítő telepítése fájlból lehetőséget, majd ezt: $INSTALL_DIR/firefox-extension/soundcloud-rpc-bridge-1.0.5-signed.xpi"
