#!/usr/bin/env bash
set -eu
BASE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/soundcloud-rpc"
mkdir -p "$LOG_DIR"
# A previous version may already have started the bridge without this lock.
if "$BASE/.venv/bin/python" -c 'import socket; s=socket.socket(); s.settimeout(1); result=s.connect_ex(("127.0.0.1",8765)); s.close(); raise SystemExit(0 if result == 0 else 1)'; then
    printf '%s\n' 'Port 8765 is already in use; reusing the existing service.' >>"$LOG_DIR/bridge.log"
elif command -v flock >/dev/null 2>&1; then
    (flock -n 9 || exit 0; exec "$BASE/.venv/bin/python" "$BASE/main.py") 9>"$LOG_DIR/bridge.lock" >>"$LOG_DIR/bridge.log" 2>&1 &
else
    "$BASE/.venv/bin/python" "$BASE/main.py" >>"$LOG_DIR/bridge.log" 2>&1 &
fi
exec "$BASE/.venv/bin/python" "$BASE/lyrics.py" >>"$LOG_DIR/lyrics.log" 2>&1
