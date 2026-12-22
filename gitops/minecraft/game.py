"""Run the game, exposing only status and allowlist additions to the join pod."""

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from typing import BinaryIO
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import UUID

# Bedrock players carry Floodgate's dot prefix, with spaces as underscores.
NAME = re.compile(r"\.?[a-zA-Z0-9_]{3,16}")
# Logged after Xbox authentication, also for players the allowlist then refuses.
BEDROCK = re.compile(
    r"^\[[^]]*\] \[[^]]*\]: Floodgate player who is logged in as"
    r" (\.[a-zA-Z0-9_]{1,15}) (00000000-0000-0000-[0-9a-f]{4}-[0-9a-f]{12}) joined$"
)
DATA = Path.cwd()
BACKUP = Path(os.environ.get("BACKUP", "/backup"))
BACKUP_EVERY = 6 * 3600
PREGEN = (
    "chunky world minecraft:overworld",
    "chunky spawn",
    "chunky shape circle",
    "chunky radius 3000",
    "chunky start",
)
TICK = re.compile(r"Average time per tick: ([0-9.]+)ms")
PERCENTILE = re.compile(r"P95: ([0-9.]+)ms")
PROGRESS = re.compile(r"\[Chunky\] Task running .* \(([0-9.]+)%\)")
# Periodic tick queries would otherwise fill the console log.
QUIET = re.compile(
    r"System chat: (The game is running normally|Target tick rate|Percentiles)"
    r"|^Average time per tick"
)
started = time.monotonic()
guard = Lock()
console_lock = Lock()
ready = Event()
saved = Event()
snapshot: bytes = b""
updated = 0.0
perf: dict = {}
bedrock: dict[str, str] = {}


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


def observe(line: str, state: dict, data: Path) -> bool:
    """Record performance and maintenance events. Return whether to echo the line."""
    if match := TICK.search(line):
        mspt = float(match[1])
        state["mspt"] = mspt
        state["tps"] = round(min(20.0, 1000 / mspt) if mspt else 20.0, 1)
    elif match := PERCENTILE.search(line):
        state["p95"] = float(match[1])
    elif match := PROGRESS.search(line):
        state["pregen"] = float(match[1])
    elif "[Chunky] Task finished for minecraft:overworld" in line:
        (data / ".pregen-done").touch()
        state["pregen"] = 100.0
    elif "System chat: Saved the game" in line:
        saved.set()
    elif match := BEDROCK.search(line):
        bedrock[match[1].lower()] = match[2]
    elif "]: Done (" in line:
        ready.set()
    return not QUIET.search(line)


def console(command: str) -> None:
    assert game.stdin is not None
    with console_lock:
        game.stdin.write(command + "\n")
        game.stdin.flush()


def stop() -> None:
    """A console stop saves and logs; a JVM signal shutdown does neither visibly."""
    try:
        console("stop")
    except (OSError, ValueError):
        game.terminate()


def relay() -> None:
    assert game.stdout is not None
    for line in game.stdout:
        if observe(line.rstrip("\n"), perf, DATA):
            sys.stdout.write(line)
            sys.stdout.flush()


def memory() -> int | None:
    try:
        return int(Path("/sys/fs/cgroup/memory.current").read_text()) >> 20
    except (OSError, ValueError):
        return None


def mirror(source: Path, target: Path) -> None:
    """Copy changed files and drop removed ones, so repeat backups stay small."""
    target.mkdir(parents=True, exist_ok=True)
    wanted = {path.name for path in source.iterdir()}
    for path in target.iterdir():
        if path.name not in wanted:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    for path in source.iterdir():
        copy = target / path.name
        if path.is_dir():
            mirror(path, copy)
            continue
        info = path.stat()
        if copy.is_file():
            old = copy.stat()
            if old.st_size == info.st_size and old.st_mtime_ns == info.st_mtime_ns:
                continue
        shutil.copy2(path, copy)


def back_up() -> None:
    saved.clear()
    console("save-off")
    try:
        console("save-all flush")
        if not saved.wait(300):
            raise TimeoutError("save-all did not finish")
        mirror(DATA / "world", BACKUP / "world")
        for path in DATA.glob("*.json"):
            shutil.copy2(path, BACKUP / path.name)
        (BACKUP / "backup-complete").write_text(
            time.strftime("%FT%TZ\n", time.gmtime())
        )
        print("Backed up the world to the NFS claim", flush=True)
    finally:
        console("save-on")


def backups() -> None:
    while True:
        time.sleep(BACKUP_EVERY)
        # Wait out 00:00-02:30 CST, when nightly NAS backups saturate the disk.
        while 6 <= time.gmtime().tm_hour < 9:
            time.sleep(600)
        try:
            back_up()
        except (OSError, TimeoutError) as exc:
            print(f"World backup failed: {exc}", flush=True)


def monitor() -> None:
    global snapshot, updated
    rows = []
    paused = None
    ready.wait()
    if not (DATA / ".pregen-done").exists() and not (DATA / ".pregen-started").exists():
        for command in PREGEN:
            console(command)
        (DATA / ".pregen-started").touch()
    while True:
        console("tick query")
        try:
            current = players_online()
            try:
                rows = leaderboard(DATA)
            except (OSError, ValueError, KeyError, TypeError):
                print("Waiting for a consistent player save", flush=True)
            if not (DATA / ".pregen-done").exists() and paused != bool(
                current["online"]
            ):
                # Pregeneration waits while anyone is playing.
                paused = bool(current["online"])
                console("chunky pause" if paused else "chunky continue")
            snapshot = json.dumps(
                {
                    **current,
                    "uptime": int(time.monotonic() - started),
                    "stats": rows,
                    "perf": {**perf, "memory": memory()},
                }
            ).encode()
            updated = time.monotonic()
        except (OSError, EOFError, ValueError, KeyError):
            snapshot = b""
        time.sleep(10)


def allow(data: Path, uid: str, name: str) -> None:
    """Add a known profile directly, so the server never blocks on a name lookup."""
    path = data / "whitelist.json"
    profiles = read_json(path)
    profiles.append({"uuid": uid, "name": name})
    temporary = data / "whitelist.json.new"
    temporary.write_text(json.dumps(profiles, indent=2))
    temporary.replace(path)


def java_profile(name: str) -> tuple[str, str]:
    with urlopen(
        "https://api.minecraftservices.com/minecraft/profile/lookup/name/" + name,
        timeout=6,
    ) as response:
        profile = json.load(response)
    return str(UUID(profile["id"])), profile["name"]


def bedrock_profile(name: str) -> tuple[str, str]:
    """Prefer the Xbox ID from a join attempt; GeyserMC only knows past players."""
    short = name[:16]
    if uid := bedrock.get(short.lower()):
        return uid, short
    # Gamertags cannot contain underscores, so each one was a space.
    tag = name[1:].replace("_", "%20")
    with urlopen(
        "https://api.geysermc.org/v2/xbox/xuid/" + tag, timeout=6
    ) as response:
        return str(UUID(int=int(json.load(response)["xuid"]))), short


def approve(name: str) -> int:
    if not NAME.fullmatch(name):
        return 400
    with guard:
        if not snapshot or time.monotonic() - updated > 30:
            return 503
        try:
            if name.startswith("."):
                uid, known = bedrock_profile(name)
            else:
                uid, known = java_profile(name)
                if known.lower() != name.lower():
                    return 409
        except HTTPError as exc:
            return 404 if exc.code in (400, 404) else 503
        except (OSError, ValueError, KeyError):
            return 503
        try:
            if not any(p["uuid"] == uid for p in read_json(DATA / "whitelist.json")):
                allow(DATA, uid, known)
        except (OSError, ValueError, KeyError):
            return 503
        console("whitelist reload")
        return 200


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
        match = re.fullmatch(r"/approve/(\.?[A-Za-z0-9_]{3,16})", self.path)
        code = approve(match[1]) if match else 400
        self.send_response(code)
        self.end_headers()


if __name__ == "__main__":
    server = ThreadingHTTPServer(("", 8090), Control)
    game = subprocess.Popen(
        sys.argv[1:],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    signal.signal(signal.SIGTERM, lambda *_: stop())
    output = Thread(target=relay, daemon=True)
    output.start()
    Thread(target=monitor, daemon=True).start()
    Thread(target=backups, daemon=True).start()
    Thread(target=server.serve_forever, daemon=True).start()
    code = game.wait()
    output.join(10)
    sys.exit(code)
