"""Small, private request queue. Only the game deployment owns the allowlist."""

import base64
import html
import json
import os
import re
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import urlsplit

ROOT = Path(__file__).parent
QUEUE = Path(os.environ.get("QUEUE", "/requests"))
OWNER = "mc-requests.rupan.dev"
NAME = re.compile(r"[a-zA-Z0-9_]{3,16}")
lock = Lock()
recent: dict[str, list[float]] = {}


def submit(name: str, source: str) -> int:
    if not NAME.fullmatch(name):
        return 400
    with lock:
        now = time.monotonic()
        for key in list(recent):
            recent[key] = [t for t in recent[key] if t > now - 600]
            if not recent[key]:
                del recent[key]
        if len(recent) >= 500 or len(recent.get(source, [])) >= 5:
            return 429
        recent.setdefault(source, []).append(now)
        path = QUEUE / name.lower()
        if path.exists():
            return 202
        if sum(1 for _ in QUEUE.iterdir()) >= 1000:
            return 503
        temporary = QUEUE / ".new"
        temporary.write_text(name)
        temporary.replace(path)
        return 202


def inbox() -> str:
    with lock:
        rows = []
        for path in QUEUE.iterdir():
            if NAME.fullmatch(path.name):
                date = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                rows.append((date, html.escape(path.read_text())))
    body = "".join(
        f"<li><b>{name}</b> · {date:%Y-%m-%d %H:%M} UTC "
        f'<button name="name" value="{name}">Dismiss</button></li>'
        for date, name in sorted(rows, reverse=True)
    )
    return (
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<title>goops server · Requests</title><style>body{background:#101e22;"
        "color:#fff6db;font:18px system-ui;max-width:680px;margin:10vh auto;padding:20px}"
        "li{padding:16px 0}button{padding:8px;background:#a7e594}</style>"
        "<h1>Join requests</h1><p>Check each name with your friend before adding it "
        "to the Java allowlist. Dismiss removes only the request.</p>"
        f'<form method="post" action="/dismiss"><ul>{body}</ul></form>'
        + ("" if rows else "<p>No pending requests.</p>")
    )


class Handler(BaseHTTPRequestHandler):
    private = False
    timeout = 8

    def log_message(self, *args: object) -> None:
        pass

    def reply(
        self, status: int, body: str | bytes = "", kind: str = "text/plain"
    ) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header(
            "Cache-Control",
            "public, max-age=86400" if kind == "image/png" else "no-store",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Type", kind + "; charset=utf-8" if isinstance(body, str) else kind
        )
        self.send_header("Content-Length", str(len(data)))
        if status == 303:
            self.send_header("Location", "/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def owner(self) -> bool:
        return self.headers.get("Host") == OWNER and bool(
            self.headers.get("Cf-Access-Jwt-Assertion")
        )

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if self.private:
            if self.owner() and path == "/":
                self.reply(200, inbox(), "text/html")
            else:
                self.reply(403)
        elif path == "/goops-v1.png":
            self.reply(
                200,
                base64.b64decode((ROOT / "goops-v1.png.b64").read_bytes()),
                "image/png",
            )
        elif path in ("/", "/scene.js"):
            file, kind = (
                ("index.html", "text/html")
                if path == "/"
                else ("scene.js", "text/javascript")
            )
            self.reply(200, (ROOT / file).read_text(), kind)
        else:
            self.reply(404)

    def do_POST(self) -> None:
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 128 or "Transfer-Encoding" in self.headers:
                return self.reply(400)
            raw = self.rfile.read(size).decode("ascii")
            if self.private:
                if not (
                    self.owner()
                    and self.path == "/dismiss"
                    and self.headers.get("Origin") == "https://" + OWNER
                ):
                    return self.reply(403)
                field, _, name = raw.partition("=")
                if field != "name" or not NAME.fullmatch(name):
                    return self.reply(400)
                with lock:
                    (QUEUE / name.lower()).unlink(missing_ok=True)
                return self.reply(303)
            if (
                self.path != "/request"
                or self.headers.get_content_type() != "application/json"
            ):
                return self.reply(404)
            payload = json.loads(raw)
            if not isinstance(payload, dict) or not isinstance(
                payload.get("name"), str
            ):
                return self.reply(400)
            source = self.headers.get("CF-Connecting-IP", self.client_address[0])
            self.reply(submit(payload["name"], source))
        except (ValueError, UnicodeError):
            self.reply(400)
        except OSError:
            self.reply(503)


class Inbox(Handler):
    private = True


if __name__ == "__main__":
    admin = ThreadingHTTPServer(("", 8081), Inbox)
    Thread(target=admin.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("", 8080), Handler).serve_forever()
