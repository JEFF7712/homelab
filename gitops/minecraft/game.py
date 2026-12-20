"""Run vanilla Java, exposing only status and allowlist additions to the join pod."""

import json
import re
import signal
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from typing import BinaryIO
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import UUID

NAME = re.compile(r"[a-zA-Z0-9_]{3,16}")
DATA = Path.cwd()
started = time.monotonic()
guard = Lock()
snapshot: bytes = b""
updated = 0.0


def read_json(path: Path):
    return json.loads(path.read_text())


def leaderboard(data: Path) -> list[dict]:
    players = data / "world/players"
    rows = []
    for profile in read_json(data / "whitelist.json"):
        uid = str(UUID(profile["uuid"]))
        name = profile["name"]
        if not NAME.fullmatch(name):
            continue
        stats = players / "stats" / f"{uid}.json"
        if not stats.is_file():
            continue
        custom = read_json(stats).get("stats", {}).get("minecraft:custom", {})
        progress = players / "advancements" / f"{uid}.json"
        advancements = read_json(progress) if progress.exists() else {}
        completed = sum(
            isinstance(value, dict) and value.get("done") is True
            for key, value in advancements.items()
            if key.startswith("minecraft:") and not key.startswith("minecraft:recipes/")
        )
        rows.append(
            {
                "name": name,
                "minutes": custom.get("minecraft:play_time", 0) // 1200,
                "deaths": custom.get("minecraft:deaths", 0),
                "advancements": completed,
            }
        )
    return sorted(rows, key=lambda row: (-row["minutes"], row["name"].lower()))


def number(stream: BinaryIO) -> int:
    result = 0
    for shift in range(0, 35, 7):
        chunk = stream.read(1)
        if not chunk:
            raise EOFError
        result |= (chunk[0] & 127) << shift
        if chunk[0] < 128:
            return result
    raise ValueError("Invalid status length")


def players_online() -> dict:
    with socket.create_connection(("127.0.0.1", 25565), timeout=3) as conn:
        # Handshake for Java protocol 779, followed by a status request.
        conn.sendall(b"\x10\x00\x8b\x06\x09localhost\x63\xdd\x01\x01\x00")
        with conn.makefile("rb") as stream:
            if number(stream) > 2097152 or number(stream) != 0:
                raise ValueError("Bad status frame")
            size = number(stream)
            if size > 2097152:
                raise ValueError("Bad status length")
            players = json.loads(stream.read(size))["players"]
    return {
        "online": players["online"],
        "max": players["max"],
        "names": [
            p["name"] for p in players.get("sample", []) if NAME.fullmatch(p["name"])
        ],
    }


def monitor() -> None:
    global snapshot, updated
    rows = []
    while True:
        try:
            current = players_online()
            try:
                rows = leaderboard(DATA)
            except (OSError, ValueError, KeyError, TypeError):
                print("Waiting for a consistent player save", flush=True)
            snapshot = json.dumps(
                {**current, "uptime": int(time.monotonic() - started), "stats": rows}
            ).encode()
            updated = time.monotonic()
        except (OSError, EOFError, ValueError, KeyError):
            snapshot = b""
        time.sleep(10)


def approve(name: str) -> int:
    if not NAME.fullmatch(name):
        return 400
    with guard:
        if not snapshot or time.monotonic() - updated > 30:
            return 503
        try:
            with urlopen(
                "https://api.minecraftservices.com/minecraft/profile/lookup/name/"
                + name,
                timeout=6,
            ) as response:
                profile = json.load(response)
            uid = str(UUID(profile["id"]))
            if profile["name"].lower() != name.lower():
                return 409
        except HTTPError as exc:
            return 404 if exc.code in (400, 404) else 503
        except (OSError, ValueError, KeyError):
            return 503

        def listed() -> bool:
            return any(p["uuid"] == uid for p in read_json(DATA / "whitelist.json"))

        if listed():
            return 200
        # Only a validated Java username can reach this fixed console command.
        assert game.stdin is not None
        game.stdin.write(f"whitelist add {name}\n".encode())
        game.stdin.flush()
        for _ in range(40):
            time.sleep(0.25)
            try:
                if listed():
                    return 200
            except (OSError, ValueError):
                continue
        return 503


class Control(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path != "/status" or not snapshot or time.monotonic() - updated > 30:
            return self.send_error(503)
        data = snapshot
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        match = re.fullmatch(r"/approve/([A-Za-z0-9_]{3,16})", self.path)
        code = approve(match[1]) if match else 400
        self.send_response(code)
        self.end_headers()


if __name__ == "__main__":
    server = ThreadingHTTPServer(("", 8090), Control)
    game = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE)
    signal.signal(signal.SIGTERM, lambda *_: game.terminate())
    Thread(target=monitor, daemon=True).start()
    Thread(target=server.serve_forever, daemon=True).start()
    sys.exit(game.wait())
