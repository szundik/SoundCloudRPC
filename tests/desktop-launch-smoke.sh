#!/usr/bin/env bash
set -eu
# Run inside an isolated Xvfb server, against the packaged desktop entry.
desktop="$(realpath "$1")"
gio launch "$desktop"
window=''
for _ in $(seq 1 50); do
    for candidate in $(xdotool search --name 'SoundCloud RPC' 2>/dev/null || true); do
        if xwininfo -id "$candidate" | grep -q 'Map State: IsViewable'; then
            window="$candidate"
            break
        fi
    done
    if [ -n "$window" ]; then break; fi
    sleep 0.2
done
if [ -z "$window" ]; then
    printf '%s\n' 'The graphical installer window did not appear. X windows:' >&2
    for id in $(xdotool search --name . 2>/dev/null || true); do
        xdotool getwindowname "$id" >&2 || true
    done
    printf '%s\n' 'Installer processes:' >&2
    ps -eo pid,args | grep '[i]nstall-linux-gui\|[r]unpy.run_path' >&2 || true
    exit 1
fi
pid="$(xdotool getwindowpid "$window")"
case "$pid" in ''|*[!0-9]*) exit 1;; esac
# The window and process were created by this smoke test in its private display.
kill "$pid"
printf '%s\n' 'Packaged desktop entry opened the graphical installer.'
