#!/usr/bin/env bash
set -eu
# Run only with a fresh installation and its private Xvfb display in CI.
base="${XDG_DATA_HOME:?}/soundcloud-rpc"
entry="$XDG_DATA_HOME/applications/soundcloud-rpc.desktop"
export XDG_STATE_HOME="$XDG_DATA_HOME/smoke-state"
window=''
cleanup() {
    if [ -n "$window" ]; then xdotool windowkill "$window" 2>/dev/null || true; fi
    "$base/.venv/bin/python" - "$base/main.py" <<'PY'
import os, pathlib, signal, sys
expected = os.fsencode(sys.argv[1])
for cmdline in pathlib.Path('/proc').glob('[0-9]*/cmdline'):
    try:
        args = cmdline.read_bytes().split(b'\0')
        if len(args) > 1 and args[1] == expected:
            os.kill(int(cmdline.parent.name), signal.SIGTERM)
    except (OSError, ValueError):
        pass
PY
}
trap cleanup EXIT
probe=0
"$base/.venv/bin/python" "$base/bridge_probe.py" || probe=$?
if [ "$probe" -ne 1 ]; then
    printf '%s\n' 'Port 8765 is already in use before the isolated test.' >&2
    exit 1
fi
gio launch "$entry"
for _ in $(seq 1 100); do
    for candidate in $(xdotool search --name 'SoundCloud Lyrics' 2>/dev/null || true); do
        if xwininfo -id "$candidate" | grep -q 'Map State: IsViewable'; then
            window="$candidate"
            break
        fi
    done
    if [ -n "$window" ] && "$base/.venv/bin/python" "$base/bridge_probe.py"; then
        printf '%s\n' 'Installed application-menu entry opened Lyrics and started the bridge.'
        exit 0
    fi
    sleep 0.2
done
printf '%s\n' 'Installed application did not start both components.' >&2
cat "$XDG_STATE_HOME/soundcloud-rpc/bridge.log" "$XDG_STATE_HOME/soundcloud-rpc/lyrics.log" >&2 2>/dev/null || true
exit 1
