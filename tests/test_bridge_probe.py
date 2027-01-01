from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import threading
import unittest

from bridge_probe import probe_bridge


class BridgeProbeTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
