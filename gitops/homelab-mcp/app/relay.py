"""Private typed reads. No caller-supplied URL, headers, query language for logs or kube token."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
        if not slots.acquire(False):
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


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8081), Relay).serve_forever()
