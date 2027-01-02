#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/soundcloud-rpc"
APPLICATIONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

message() {
    if [[ "${SC_INSTALLER_GUI:-0}" != 1 ]] && command -v zenity >/dev/null 2>&1 && [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
        zenity --info --title="SoundCloud RPC" --text="$1" 2>/dev/null || true
    else
        printf '%s\n' "$1"
    fi
}
trap 'message "A telepítés nem sikerült. Ellenőrizd a terminálban látható hibát."' ERR

python3 -c 'import tkinter, venv' || { message "A Python Tk és venv csomagokra szükség van."; exit 1; }
if [[ -e "$INSTALL_DIR" ]]; then
    BACKUP_DIR="$(mktemp -d "${INSTALL_DIR}-backup-XXXXXXXX")"
    cp -a -- "$INSTALL_DIR/." "$BACKUP_DIR/"
    printf 'A korábbi telepítés biztonsági másolata: %s\n' "$BACKUP_DIR"
fi
mkdir -p "$INSTALL_DIR" "$APPLICATIONS_DIR"
python3 -m venv "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/python" -m pip install -r "$SOURCE_DIR/requirements.txt"
for file in artwork.py bridge_probe.py bridge_server.py discord_rpc.py lyrics.py main.py media.py models.py notifier.py tray.py updater.py requirements.txt; do
    cp -- "$SOURCE_DIR/$file" "$INSTALL_DIR/$file"
done
cp -- "$SOURCE_DIR/soundcloud-rpc.svg" "$INSTALL_DIR/soundcloud-rpc.svg"
mkdir -p "$INSTALL_DIR/firefox-extension"
cp -R -- "$SOURCE_DIR/firefox-extension/." "$INSTALL_DIR/firefox-extension/"
python3 - "$SOURCE_DIR" "$INSTALL_DIR" <<'PY'
import hashlib, pathlib, sys, urllib.request
source, target = map(pathlib.Path, sys.argv[1:])
name = 'soundcloud-rpc-bridge-1.0.9-signed.xpi'
expected = 'c1e63cab4afddfa04a1d98bed8979f124239892bc8ea95d39c92439f7c453a9c'
url = 'https://raw.githubusercontent.com/szundik/SoundCloudRPC/feature/installer-refresh/firefox-extension/' + name
try:
    with urllib.request.urlopen(url, timeout=20) as response:
        data = response.read(2_000_001)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('XPI checksum mismatch')
    print('Signed Firefox extension downloaded and verified.')
except Exception as error:
    bundled = source / 'firefox-extension' / name
    if not bundled.is_file() or hashlib.sha256(bundled.read_bytes()).hexdigest() != expected:
        raise SystemExit(f'Could not obtain verified Firefox extension: {error}')
    data = bundled.read_bytes()
    print(f'Download unavailable; using verified bundled extension: {error}')
(target / 'firefox-extension' / name).write_bytes(data)
PY
cp -- "$SOURCE_DIR/launch-linux.sh" "$INSTALL_DIR/launch-linux.sh"
chmod +x "$INSTALL_DIR/launch-linux.sh"

python3 - "$INSTALL_DIR" "$APPLICATIONS_DIR" <<'PY'
from pathlib import Path
import sys
base, applications = map(Path, sys.argv[1:])
def quote(value):
    return '"' + str(value).replace('%', '%%').replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$') + '"'
icon = str(base / 'soundcloud-rpc.svg').replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r')
entry = '[Desktop Entry]\nType=Application\nName=SoundCloud RPC\nComment=SoundCloud lyrics and Discord presence\nExec={}\nIcon={}\nTerminal=false\nCategories=AudioVideo;Audio;\n'.format(quote(base / 'launch-linux.sh'), icon)
(applications / 'soundcloud-rpc.desktop').write_text(entry, encoding='utf-8')
PY
message "A SoundCloud RPC települt. Indítsd el az alkalmazásmenüből. Firefoxban a Bővítmények és témák oldalon válaszd a fogaskerék > Kiegészítő telepítése fájlból lehetőséget, majd ezt: $INSTALL_DIR/firefox-extension/soundcloud-rpc-bridge-1.0.9-signed.xpi"
