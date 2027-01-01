import logging
import math
import socket
import threading
import time
from typing import Any

from flask import Flask, jsonify, request
from flask_cors import CORS
from werkzeug.serving import ThreadedWSGIServer


app = Flask(__name__)


CORS(
    app,
    resources={
        r"/now-playing": {
            "origins": ["https://soundcloud.com"]
        }
    },
)


logging.getLogger("werkzeug").setLevel(logging.ERROR)


_current_song: dict[str, Any] | None = None
_last_update: float = 0.0
_lock = threading.Lock()


def _playback_seconds(value: Any) -> float:
    """Normalize missing, negative and non-finite playback times."""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return max(0.0, value) if math.isfinite(value) else 0.0


def _audio_levels(value: Any) -> list[float] | None:
    """Accept only a small, bounded set of aggregate visualization levels."""
    if not isinstance(value, list) or len(value) != 12:
        return None
    result = []
    for level in value:
        if isinstance(level, bool) or not isinstance(level, (int, float)):
            return None
        try:
            level = float(level)
        except (OverflowError, ValueError):
            return None
        if not math.isfinite(level):
            return None
        result.append(max(0.0, min(1.0, level)))
    return result


@app.post("/now-playing")
def now_playing():
    global _current_song, _last_update

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({
            "ok": False,
            "error": "Invalid JSON"
        }), 400

    if data.get("source") != "soundcloud":
        return jsonify({
            "ok": False,
            "error": "Invalid source"
        }), 403

    title = str(
        data.get("title", "")
    ).strip()

    artist = str(
        data.get("artist", "")
    ).strip()

    if not title:
        return jsonify({
            "ok": False,
            "error": "Missing title"
        }), 400

    position = _playback_seconds(data.get("position", 0.0))
    duration = _playback_seconds(data.get("duration", 0.0))

    cleaned_data = {
        "source": "soundcloud",
        "title": title,
        "artist": artist or "Unknown artist",
        "playing": bool(
            data.get("playing", False)
        ),
        "position": position,
        "duration": duration,
        "artwork": str(
            data.get("artwork", "")
        ).strip(),
        "page_url": str(
            data.get("page_url", "")
        ).strip(),
    }

    meter_states = {
        "waiting", "no_audio_element", "not_playing", "capture_unavailable",
        "no_audio_track", "capture_error", "context_suspended", "silent_stream",
        "warming_up", "active",
    }
    meter_state = data.get("audio_state")
    if isinstance(meter_state, str) and meter_state in meter_states:
        cleaned_data["audio_state"] = meter_state

    levels = _audio_levels(data.get("audio_levels"))
    if levels is not None:
        cleaned_data["audio_levels"] = levels

    with _lock:
        _current_song = cleaned_data
        _last_update = time.monotonic()

    app.logger.info(
        "%s %s - %s | Position: %.2fs / %.2fs",
        "Playing" if cleaned_data["playing"] else "Paused",
        cleaned_data["artist"], cleaned_data["title"],
        cleaned_data["position"], cleaned_data["duration"],
    )

    return jsonify({
        "ok": True
    })


@app.get("/now-playing")
def get_now_playing():
    with _lock:
        if _current_song is None:
            return jsonify({
                "ok": False,
                "song": None
            }), 404

        age = (
            time.monotonic()
            - _last_update
        )

        if age > 10:
            return jsonify({
                "ok": False,
                "song": None
            }), 404

        return jsonify(_current_song)


def get_current_song_data(
    max_age_seconds: float = 10.0,
) -> dict[str, Any] | None:

    with _lock:
        if _current_song is None:
            return None

        age = (
            time.monotonic()
            - _last_update
        )

        if age > max_age_seconds:
            return None

        return _current_song.copy()


class BridgeStartError(RuntimeError):
    """The local bridge could not reserve its listening port."""


class ExclusiveBridgeServer(ThreadedWSGIServer):
    def server_bind(self):
        # Windows SO_REUSEADDR can permit multiple processes to bind the same
        # address. Request exclusive ownership before the listener is bound.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.allow_reuse_address = False
        super().server_bind()


def start_bridge_server(host: str = "127.0.0.1", port: int = 8765):
    # Bind before starting the background thread. Flask's app.run() exits only
    # the worker thread on a bind failure, otherwise leaving a broken app up.
    try:
        server = ExclusiveBridgeServer(host, port, app)
    except (OSError, SystemExit) as error:
        raise BridgeStartError(f"Unable to start bridge on {host}:{port}") from error

    thread = threading.Thread(
        target=server.serve_forever,
        daemon=True,
        name="SoundCloudBridge",
    )
    try:
        thread.start()
    except BaseException:
        server.server_close()
        raise

    print(
        "🌉 SoundCloud bridge elindult: "
        f"{host}:{server.port}"
    )

    return server


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=8765,
        debug=False,
        use_reloader=False,
    )
