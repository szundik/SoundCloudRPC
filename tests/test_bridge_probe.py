from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import redirect_stderr
import io
import socket
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from bridge_probe import probe_bridge
from bridge_server import BridgeStartError, start_bridge_server


class BridgeProbeTests(unittest.TestCase):
    def test_bridge_binds_before_starting_and_releases_port(self):
        server = start_bridge_server(port=0)
        port = server.port
        try:
            self.assertEqual(probe_bridge(port), "bridge")
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(BridgeStartError):
                    start_bridge_server(port=port)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(probe_bridge(port), "free")
        restarted = start_bridge_server(port=port)
        try:
            self.assertEqual(probe_bridge(port), "bridge")
        finally:
            restarted.shutdown()
            restarted.server_close()

    def test_existing_reusable_listener_is_not_replaced(self):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(BridgeStartError):
                    start_bridge_server(port=port)
            # The original listener is still the port owner.
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                pass

    def test_existing_bridge_and_unrelated_services(self):
        class Handler(BaseHTTPRequestHandler):
            status, body = 404, b'{"ok":false,"song":null}'
            def do_GET(self):
                self.send_response(self.status)
                self.end_headers()
                self.wfile.write(self.body)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        self.assertEqual(probe_bridge(port), "bridge")
        Handler.status, Handler.body = 200, b'{"source":"soundcloud","title":"Example"}'
        self.assertEqual(probe_bridge(port), "bridge")
        Handler.status, Handler.body = 200, b'<html>other service</html>'
        self.assertEqual(probe_bridge(port), "other")
        Handler.status, Handler.body = 500, b'{}'
        self.assertEqual(probe_bridge(port), "other")

    def test_free_port(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
            self.assertEqual(probe_bridge(port), "free")


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux launcher integration")
class LinuxLauncherTests(unittest.TestCase):
    def test_conflict_and_existing_bridge(self):
        class Handler(BaseHTTPRequestHandler):
            body = b"unrelated service"
            status = 200
            def do_GET(self):
                self.send_response(self.status)
                self.end_headers()
                self.wfile.write(self.body)
            def log_message(self, *args):
                pass
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
        except OSError:
            self.skipTest("Port 8765 is already in use")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo = Path(__file__).resolve().parents[1]
            for name in ("launch-linux.sh", "bridge_probe.py"):
                shutil.copy2(repo / name, root / name)
            binary = root / ".venv" / "bin"
            binary.mkdir(parents=True)
            (binary / "python").symlink_to(sys.executable)
            (root / "lyrics.py").write_text("from pathlib import Path; Path(__file__).with_name('opened').touch()")
            (root / "main.py").write_text("from pathlib import Path; Path(__file__).with_name('bridge-started').touch()")
            utilities = root / "bin"
            utilities.mkdir()
            notify = utilities / "notify-send"
            notify.write_text("#!/bin/sh\nexit 0\n")
            notify.chmod(0o755)
            env = dict(os.environ, XDG_STATE_HOME=str(root / "state"),
                       PATH=str(utilities) + os.pathsep + os.environ.get("PATH", ""))
            env.pop("DISPLAY", None)
            env.pop("WAYLAND_DISPLAY", None)
            command = ["bash", str(root / "launch-linux.sh")]
            result = subprocess.run(command, env=env, timeout=10)
            self.assertEqual(result.returncode, 1)
            self.assertFalse((root / "opened").exists())
            self.assertIn("8765", (root / "state/soundcloud-rpc/bridge.log").read_text())
            Handler.status, Handler.body = 404, b'{"ok":false,"song":null}'
            result = subprocess.run(command, env=env, timeout=10)
            self.assertEqual(result.returncode, 0)
            self.assertTrue((root / "opened").exists())
            self.assertFalse((root / "bridge-started").exists())


if __name__ == "__main__":
    unittest.main()
