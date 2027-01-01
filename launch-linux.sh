#!/usr/bin/env bash
set -eu
BASE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/soundcloud-rpc"
mkdir -p "$LOG_DIR"
# Reuse only the compatible local bridge, never an unrelated service on 8765.
if "$BASE/.venv/bin/python" "$BASE/bridge_probe.py"; then
    probe=0
else
    probe=$?
fi
if [ "$probe" -eq 0 ]; then
    printf '%s\n' 'Existing SoundCloud bridge found; reusing it.' >>"$LOG_DIR/bridge.log"
elif [ "$probe" -ne 1 ]; then
    message='A 8765-ös portot egy másik alkalmazás használja. Zárd be, majd indítsd újra a SoundCloud RPC-t.'
    printf '%s\n' "$message" >>"$LOG_DIR/bridge.log"
    if command -v zenity >/dev/null 2>&1 && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
        zenity --error --title="SoundCloud RPC" --text="$message" 2>/dev/null || true
    elif command -v notify-send >/dev/null 2>&1; then
        notify-send --app-name="SoundCloud RPC" "SoundCloud RPC" "$message" 2>/dev/null || true
    fi
    exit 1
elif command -v flock >/dev/null 2>&1; then
    (flock -n 9 || exit 0; exec "$BASE/.venv/bin/python" "$BASE/main.py") 9>"$LOG_DIR/bridge.lock" >>"$LOG_DIR/bridge.log" 2>&1 &
else
    "$BASE/.venv/bin/python" "$BASE/main.py" >>"$LOG_DIR/bridge.log" 2>&1 &
fi
exec "$BASE/.venv/bin/python" "$BASE/lyrics.py" >>"$LOG_DIR/lyrics.log" 2>&1
