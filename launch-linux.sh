#!/usr/bin/env bash
set -eu
BASE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/soundcloud-rpc"
mkdir -p "$LOG_DIR"
# Keep one bridge process even when the launcher is opened again.
if command -v flock >/dev/null 2>&1; then
    (flock -n 9 || exit 0; exec "$BASE/.venv/bin/python" "$BASE/main.py") 9>"$LOG_DIR/bridge.lock" >>"$LOG_DIR/bridge.log" 2>&1 &
else
    "$BASE/.venv/bin/python" "$BASE/main.py" >>"$LOG_DIR/bridge.log" 2>&1 &
fi
exec "$BASE/.venv/bin/python" "$BASE/lyrics.py" >>"$LOG_DIR/lyrics.log" 2>&1
