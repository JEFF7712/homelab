"""Private typed reads. No caller-supplied URL, headers, query language for logs or kube token."""

import json
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import BaseRequestHandler, ThreadingTCPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from queries import observe
from server import encode, sanitize, slots


class Relay(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        if not self.path.startswith("/observe?") or len(self.path) > 32768:
            return self.send_error(400)
        if not slots.acquire(timeout=5):
            return self.send_error(429)
        try:
            fields = parse_qs(
                urlsplit(self.path).query, strict_parsing=True, max_num_fields=2
            )
            rows = observe(fields["tool"][0], json.loads(fields["args"][0]))
            data = encode(sanitize(rows))
        except (
            ValueError,
            OSError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
            IndexError,
        ):
            return self.send_error(502)
        finally:
            slots.release()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class LocalNode(BaseRequestHandler):
    """One fixed SSH destination. Both SSH endpoints authenticate end to end."""

    def handle(self) -> None:
        if not slots.acquire(False):
            return
        try:
            deadline = time.monotonic() + 16
            with socket.create_connection(("10.0.30.14", 22), timeout=4) as upstream:
                self.request.settimeout(4)
                peers = {self.request: upstream, upstream: self.request}
                while time.monotonic() < deadline:
                    ready, _, _ = select.select(
                        list(peers), [], [], max(0, deadline - time.monotonic())
                    )
                    for source in ready:
                        chunk = source.recv(32768)
                        if not chunk:
                            return
                        peers[source].sendall(chunk)
        except OSError:
            return
        finally:
            slots.release()


if __name__ == "__main__":
    local_node = ThreadingTCPServer(("", 8022), LocalNode)
    threading.Thread(target=local_node.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("", 8081), Relay).serve_forever()
