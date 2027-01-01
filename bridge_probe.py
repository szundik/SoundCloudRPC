"""Recognize an existing local bridge before reusing its listening port."""

import json
import socket
import urllib.error
import urllib.request


def probe_bridge(port=8765):
    with socket.socket() as connection:
        connection.settimeout(1)
        if connection.connect_ex(("127.0.0.1", port)) != 0:
            return "free"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            response = opener.open(f"http://127.0.0.1:{port}/now-playing", timeout=1)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status not in (200, 404):
                return "other"
            data = json.loads(response.read(4097))
            if response.status == 200 and isinstance(data, dict) and data.get("source") == "soundcloud":
                return "bridge"
            if response.status == 404 and data == {"ok": False, "song": None}:
                return "bridge"
    except (OSError, ValueError, UnicodeError):
        pass
    return "other"


if __name__ == "__main__":
    import sys
    sys.exit({"bridge": 0, "free": 1, "other": 2}[probe_bridge()])
