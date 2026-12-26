"""Start the model server when a request arrives and stop it when idle.

Serves the `llm` address all the time without a GPU. A request scales the
`llm-server` Deployment to one, waits for it, and is proxied; after
IDLE_SECONDS without requests the Deployment goes back to zero, which frees
its GPU and memory for Jobs. See docs/runbooks/inference.md.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import select
import signal
import socket
import ssl
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM_HOST = os.environ.get("UPSTREAM_HOST", "llm-server")
UPSTREAM_PORT = int(os.environ.get("UPSTREAM_PORT", "8080"))
IDLE_SECONDS = float(os.environ.get("IDLE_SECONDS", "600"))
# Clients give up after 600 s; answer 503 (they retry it) before that.
START_SECONDS = float(os.environ.get("START_SECONDS", "540"))
REPLY_SECONDS = 900
SCALE_PATH = "/apis/apps/v1/namespaces/inference/deployments/llm-server/scale"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "host"}

log = logging.getLogger("llm-gateway")


def kubernetes(method: str, body: dict | None = None) -> dict:
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    request = urllib.request.Request(
        f"https://{host}:{port}{SCALE_PATH}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {(SERVICE_ACCOUNT / 'token').read_text()}",
            "Content-Type": "application/merge-patch+json",
        },
    )
    context = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    with urllib.request.urlopen(request, timeout=30, context=context) as response:
        return json.loads(response.read())


def scale(replicas: int) -> None:
    if kubernetes("GET")["spec"].get("replicas", 0) != replicas:
        kubernetes("PATCH", {"spec": {"replicas": replicas}})
        log.info("scaled llm-server to %d", replicas)


class Server:
    """Counts requests; the lock keeps a stop from racing a new request."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = 0
        self.last_used = time.monotonic()

    def __enter__(self) -> None:
        with self.lock:
            scale(1)
            self.active += 1

    def __exit__(self, *_: object) -> None:
        with self.lock:
            self.active -= 1
            self.last_used = time.monotonic()

    def stop_if_idle(self) -> None:
        with self.lock:
            idle = time.monotonic() - self.last_used
            if self.active == 0 and idle >= IDLE_SECONDS:
                scale(0)

    def watch(self) -> None:
        while True:
            time.sleep(min(30, IDLE_SECONDS))
            try:
                self.stop_if_idle()
            except Exception:
                log.exception("could not stop llm-server")


server = Server()


def ready() -> bool:
    connection = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=5)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def hung_up(client: socket.socket, wait: float = 0) -> bool:
    if not select.select([client], [], [], wait)[0]:
        return False
    try:
        return client.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.0: each reply ends by closing, so streams need no framing here.

    def do_GET(self) -> None:
        if self.path == "/health":
            self.reply(200, "ok")
        else:
            self.forward()

    def do_POST(self) -> None:
        self.forward()

    def reply(self, status: int, message: str) -> None:
        body = json.dumps({"status": message}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if status == 503:
            self.send_header("Retry-After", "60")
        self.end_headers()
        self.wfile.write(body)

    def forward(self) -> None:
        if self.headers.get("Transfer-Encoding"):
            self.reply(411, "send a Content-Length")
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            with server:
                self.proxy(body)
        except (OSError, http.client.HTTPException) as error:
            log.warning("%s %s failed: %s", self.command, self.path, error)
            # Harmless when the client is what failed or the reply had begun.
            if not self.started:
                self.reply(503, "the model server is unavailable")

    started = False

    def proxy(self, body: bytes) -> None:
        began = time.monotonic()
        while not ready():
            if hung_up(self.connection, wait=2):
                log.info("client left while llm-server was starting")
                self.started = True
                return
            if time.monotonic() - began > START_SECONDS:
                self.reply(503, "no GPU was free in time")
                return
        waited = time.monotonic() - began
        upstream = http.client.HTTPConnection(
            UPSTREAM_HOST, UPSTREAM_PORT, timeout=REPLY_SECONDS
        )
        try:
            headers = {
                name: value
                for name, value in self.headers.items()
                if name.lower() not in HOP_HEADERS
            }
            upstream.request(self.command, self.path, body or None, headers)
            # Closing the connection makes llama-server drop the work of a
            # client that gave up, instead of finishing it ahead of others.
            while not select.select([upstream.sock], [], [], 1)[0]:
                if hung_up(self.connection):
                    log.info("client left before the reply")
                    self.started = True
                    return
                if time.monotonic() - began > START_SECONDS + REPLY_SECONDS:
                    raise TimeoutError("no reply from llm-server")
            response = upstream.getresponse()
            self.started = True
            self.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in HOP_HEADERS:
                    self.send_header(name, value)
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
        finally:
            upstream.close()
        log.info(
            "%s %s %d, waited %.0f s for the server, %.0f s in all",
            self.command,
            self.path,
            response.status,
            waited,
            time.monotonic() - began,
        )

    def log_message(self, format: str, *args: object) -> None:
        pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    threading.Thread(target=server.watch, daemon=True).start()
    listener = ThreadingHTTPServer(("", 8080), Handler)
    listener.daemon_threads = True
    listener.serve_forever()


if __name__ == "__main__":
    main()
