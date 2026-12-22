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
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).parent
QUEUE = Path(os.environ.get("QUEUE", "/requests"))
GAME = os.environ.get("GAME_URL", "http://game:8090")
OWNER = "mc-requests.rupan.dev"
# A leading dot marks a Bedrock gamertag, as Floodgate names them in game.
NAME = re.compile(r"\.?[a-zA-Z0-9_]{3,16}")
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
        if sum(1 for p in QUEUE.iterdir() if NAME.fullmatch(p.name)) >= 1000:
            return 503
        temporary = QUEUE / ".new-"
        temporary.write_text(name)
        temporary.replace(path)
        return 202


def pending() -> list[tuple[int, str]]:
    rows = []
    for path in QUEUE.iterdir():
        if NAME.fullmatch(path.name):
            name = path.read_text()
            if NAME.fullmatch(name) and name.lower() == path.name:
                rows.append((path.stat().st_mtime_ns, name))
    return sorted(rows, reverse=True)


def game_status() -> dict:
    with urlopen(GAME + "/status", timeout=3) as reply:
        return json.load(reply)


def health(perf: dict) -> str:
    """Owner-only performance line from the game's console probes."""
    parts = []
    if isinstance(perf.get("tps"), (int, float)):
        parts.append(f"{perf['tps']:.1f} TPS")
    if isinstance(perf.get("mspt"), (int, float)):
        parts.append(f"{perf['mspt']:.1f} ms/tick")
    if isinstance(perf.get("p95"), (int, float)):
        parts.append(f"p95 {perf['p95']:.1f} ms")
    if isinstance(perf.get("memory"), int):
        parts.append(f"{perf['memory']} MiB memory")
    if isinstance(perf.get("pregen"), (int, float)) and perf["pregen"] < 100:
        parts.append(f"terrain pregeneration {perf['pregen']:.1f}%")
    return " · ".join(parts) or "Collecting performance data"


def inbox() -> str:
    with lock:
        rows = pending()
    try:
        perf = health(game_status().get("perf") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        perf = "Server unavailable"
    body = ""
    for stamp, name in rows:
        date = datetime.fromtimestamp(stamp / 1e9, timezone.utc)
        body += (
            f'<form method="post"><div><strong>{html.escape(name)}</strong>'
            f"<small>{'Bedrock' if name.startswith('.') else 'Java'} · {date:%d %b %Y · %H:%M} UTC</small></div>"
            f'<input type="hidden" name="name" value="{name}">'
            '<button formaction="/approve">Approve</button>'
            '<button class="deny" formaction="/dismiss">Reject</button></form>'
        )
    return (
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<title>goops server · Requests</title><style>body{background:#101e22;"
        "color:#fff6db;font:16px system-ui;max-width:680px;margin:8vh auto;padding:20px}"
        "form{padding:18px;background:#1d3140;display:flex;gap:10px;flex-wrap:wrap}"
        "strong,small{display:block}small{color:#afc8d7}div{flex:1;min-width:160px}"
        "button{cursor:pointer;padding:12px;font-weight:bold;background:#abe065;border:0}"
        ".deny{color:#ffbdba;background:#472c36}"
        ".perf{color:#afc8d7;background:#1d3140;padding:10px 18px}</style>"
        f'<p class="perf">{html.escape(perf)}</p>'
        "<h1>Join requests</h1><p>Confirm each name with your friend. Approving adds "
        "their Java or Bedrock account to the live allowlist. Rejecting clears the request.</p>"
        + (body or "<p>No pending requests.</p>")
    )


def decide(name: str, approve: bool) -> tuple[int, str]:
    path = QUEUE / name.lower()
    with lock:
        if not path.exists() or path.read_text() != name:
            return 409, "Request already handled. Refresh your inbox."
        stamp = path.stat().st_mtime_ns
    if approve:
        try:
            with urlopen(
                Request(GAME + "/approve/" + name, data=b""), timeout=20
            ) as response:
                if response.status != 200:
                    return 503, "Approval unconfirmed. Please retry."
        except HTTPError as exc:
            if exc.code == 404:
                if name.startswith("."):
                    return 404, (
                        "Xbox ID not known yet. Ask your friend to try joining once "
                        "from Bedrock, then approve again."
                    )
                return 404, "Java profile not found. Check the spelling and try again."
            return 503, "Server unavailable. Your request is still pending."
        except OSError:
            return 503, "Approval unconfirmed. Please retry."
    with lock:
        if path.exists() and path.stat().st_mtime_ns == stamp:
            path.unlink()
            (QUEUE / (".sent-" + path.name)).unlink(missing_ok=True)
    return 303, ""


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
        return (
            self.headers.get("Host") == OWNER
            and self.headers.get("Cf-Access-Authenticated-User-Email", "").lower()
            == "rupanpandyan@gmail.com"
            and bool(self.headers.get("Cf-Access-Jwt-Assertion"))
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
        elif path == "/status":
            try:
                status = game_status()
                status.pop("perf", None)
                self.reply(200, json.dumps(status), "application/json")
            except (OSError, ValueError, AttributeError):
                self.reply(503, '{"unavailable":true}', "application/json")
        elif path == "/icon.png":
            self.reply(
                200, base64.b64decode((ROOT / "icon.png.b64").read_bytes()), "image/png"
            )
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
                    and self.path in ("/dismiss", "/approve")
                    and self.headers.get("Origin") == "https://" + OWNER
                ):
                    return self.reply(403)
                field, _, name = raw.partition("=")
                if field != "name" or not NAME.fullmatch(name):
                    return self.reply(400)
                return self.reply(*decide(name, self.path == "/approve"))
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


class Mail(Handler):
    """Only the notifier pod can reach this listener."""

    def do_GET(self) -> None:
        if self.path != "/pending":
            return self.reply(404)
        with lock:
            items = [
                (str(stamp), name)
                for stamp, name in reversed(pending())
                if not (QUEUE / (".sent-" + name.lower())).exists()
            ]
        self.reply(200, json.dumps(items[:25]), "application/json")

    def do_POST(self) -> None:
        match = re.fullmatch(r"/sent/([0-9]{1,22})/(\.?[a-zA-Z0-9_]{3,16})", self.path)
        if not match:
            return self.reply(400)
        stamp, name = match.groups()
        with lock:
            path = QUEUE / name.lower()
            if path.exists() and str(path.stat().st_mtime_ns) == stamp:
                (QUEUE / (".sent-" + path.name)).touch()
        self.reply(204)


class Inbox(Handler):
    private = True


if __name__ == "__main__":
    mail = ThreadingHTTPServer(("", 8082), Mail)
    Thread(target=mail.serve_forever, daemon=True).start()
    admin = ThreadingHTTPServer(("", 8081), Inbox)
    Thread(target=admin.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("", 8080), Handler).serve_forever()
