#!/usr/bin/env python3
"""Use the shared GPU pool, and lend it your GPU.

Your Jobs:
  gpu-pool login                        save the key from your invite
  gpu-pool verify --key PUBKEY          verify the signed client release
  gpu-pool status [--json]              machines, queue and everyone's credits
  gpu-pool plan [options]               check which machines fit, without submitting
  gpu-pool jobs [--mine] [--json]       list visible Jobs
  gpu-pool inspect JOB                  Job status and resource settings
  gpu-pool attempts JOB                 history of previous attempts
  gpu-pool checkpoints JOB              current and previous snapshots
  gpu-pool rerun JOB                    submit a fresh copy and print its ID
  gpu-pool put LOCAL_DIR FOLDER         upload a directory's contents
  gpu-pool run [options] IMAGE -- CMD   queue a Job (see run --help)
  gpu-pool wait JOB [--json]            stream logs or emit a final JSON status
  gpu-pool logs JOB                     output so far
  gpu-pool cancel JOB
  gpu-pool get FOLDER LOCAL_DIR         download; a Job's results are jobs/JOB
  gpu-pool ls [FOLDER]
  gpu-pool rm PATH

Your GPU (Linux with Docker, the NVIDIA driver and its container toolkit):
  gpu-pool lend [options]               share it (see lend --help)
  gpu-pool pause [--minutes N]          stop now, optionally resume later
  gpu-pool drain                        finish current work, take no new Jobs
  gpu-pool resume
  gpu-pool machine [--watch] [--json]   status and opt-in live GPU readings
  gpu-pool upgrade                      upgrade a drained helper, keep its settings
  gpu-pool wake NAME                    wake an authorized machine on this LAN
  gpu-pool benchmark --local            measure throughput in a CuPy environment
  gpu-pool unlend [--name NAME]         uninstall or retry remote removal

One file, Python 3.9 or later, no dependencies.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import hashlib
import json
import os
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlencode

VERSION = "2"
DEFAULT_URL = "https://gpu.rupan.dev"
CHUNK = 16 * 1024**2
GIB = 1024**3


def config_folder() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "gpu-pool"


class Failure(Exception):
    """A problem to print, not to trace."""


class HubError(Failure):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Api:
    def __init__(self, url: str, key: str) -> None:
        self.url = url.rstrip("/")
        self.key = key
        self.cache: InputCache | None = None

    def open(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        data: bytes | None = None,
        timeout: float = 60,
    ) -> Any:
        address = f"{self.url}/api/{path}" + (f"?{urlencode(query)}" if query else "")
        request = urllib.request.Request(
            address,
            data=data,
            method=method,
            # Cloudflare turns away Python's default agent.
            headers={
                "Authorization": f"Bearer {self.key}",
                "User-Agent": f"gpu-pool/{VERSION}",
                "Content-Type": "application/octet-stream",
            },
        )
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            text = error.read(2000).decode(errors="replace")
            with contextlib.suppress(ValueError, KeyError, TypeError):
                text = json.loads(text)["error"]
            raise HubError(error.code, text or str(error)) from None
        except OSError as error:
            raise HubError(0, f"cannot reach {self.url}: {error}") from None

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        query: dict[str, Any] | None = None,
        data: bytes | None = None,
        timeout: float = 60,
        attempts: int = 1,
    ) -> Any:
        if body is not None:
            data = json.dumps(body).encode()
        for attempt in range(attempts):
            try:
                with self.open(method, path, query, data, timeout) as response:
                    return json.load(response)
            except HubError as error:
                if attempt + 1 == attempts or 400 <= error.status < 500:
                    raise
                time.sleep(min(30, 2**attempt))
            except (OSError, ValueError) as error:
                if attempt + 1 == attempts:
                    raise HubError(0, f"bad answer from the hub: {error}") from None
                time.sleep(min(30, 2**attempt))
        raise AssertionError("unreachable")


# --- files


def safe_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise Failure(f"unsafe path {value!r}")
    return path


def local_files(folder: Path) -> Iterator[tuple[str, Any, os.stat_result]]:
    """Regular files as (relative name, opener, status), never through a link.

    A Job may rearrange its folder while a helper with more rights uploads it,
    so names are resolved from open directories, not from paths."""

    def scan_failed(error: OSError) -> None:
        raise error

    if not stat.S_ISDIR(folder.lstat().st_mode):
        raise Failure("output is not a directory")
    if not hasattr(os, "fwalk"):
        for parent, _, names in os.walk(folder, onerror=scan_failed):
            for name in names:
                path = Path(parent) / name
                if path.is_file() and not path.is_symlink():
                    relative = path.relative_to(folder).as_posix()
                    yield relative, lambda path=path: path.open("rb"), path.stat()
        return
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    for parent, _, names, handle in os.fwalk(
        folder, follow_symlinks=False, onerror=scan_failed
    ):
        for name in names:
            status = os.stat(name, dir_fd=handle, follow_symlinks=False)
            if stat.S_ISREG(status.st_mode):
                relative = (Path(parent) / name).relative_to(folder).as_posix()

                def opener(name: str = name, handle: int = handle) -> Any:
                    return os.fdopen(os.open(name, flags, dir_fd=handle), "rb")

                yield relative, opener, status


def checksum(file: Any) -> str:
    digest = hashlib.sha256()
    while data := file.read(1024**2):
        digest.update(data)
    return digest.hexdigest()


def upload_file(
    api: Api, file: Any, remote: str, status: os.stat_result, sha: str
) -> None:
    file.seek(0)
    offset = 0
    upload = secrets.token_hex(16)
    while True:
        wanted = min(CHUNK, status.st_size - offset)
        data = file.read(wanted)
        if len(data) != wanted:
            raise Failure(f"{remote} changed during upload")
        query = {
            "path": remote,
            "offset": offset,
            "total": status.st_size,
            "mtime": status.st_mtime,
            "mode": status.st_mode & 0o777,
            "sha256": sha,
            "upload": upload,
        }
        api.call(
            "PUT", "files/content", query=query, data=data, timeout=300, attempts=5
        )
        offset += len(data)
        if offset >= status.st_size:
            return


def upload_tree(
    api: Api, folder: Path, remote: str, mirror: bool = False, final: bool = False
) -> int:
    if final:
        api.call("POST", "checkpoint", {"begin": True}, attempts=5)
    listed = api.call("GET", "files", query={"path": remote}, attempts=5)
    known = {item["path"]: item for item in listed}
    count = 0
    manifest = {}
    for relative, opener, status in local_files(folder):
        if mirror and relative.endswith((".tmp", ".part")):
            continue
        name = f"{remote}/{relative}"
        with opener() as file:
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or not os.path.samestat(before, status):
                raise Failure(f"{relative} changed during scan")
            sha = checksum(file)
            if known.get(name, {}).get("sha256") != sha or known[name]["mode"] != (
                0o600 | (before.st_mode & 0o155)
            ):
                upload_file(api, file, name, before, sha)
                count += 1
            if os.fstat(file.fileno()).st_ctime_ns != before.st_ctime_ns:
                raise Failure(f"{relative} changed during upload")
            manifest[name] = sha
    if mirror and api.key.startswith("gj_"):
        api.call("POST", "checkpoint", {"files": manifest, "final": final}, attempts=5)
    elif mirror:
        for name in known.keys() - manifest.keys():
            api.call("DELETE", "files", query={"path": name}, attempts=5)
    return count


class InputCache:
    """An opt-in, root-only download cache outside the mounted job workspace.

    Each helper has one active attempt. A hit still requires an authenticated
    listing, and copies bytes to a fresh inode before the job sees them.
    """

    def __init__(self, root: Path, origin: str, owner: str, limit: int) -> None:
        self.root = root
        self.namespace = hashlib.sha256(
            json.dumps([origin, owner]).encode()
        ).hexdigest()
        self.limit = limit
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.queue: dict[Path, int] = {}
        self.used = 0
        for item in sorted(root.iterdir(), key=lambda path: path.stat().st_mtime_ns):
            if item.name.startswith(".partial-"):
                item.unlink()
            elif item.is_file():
                size = item.stat().st_size
                self.queue[item] = size
                self.used += size
        self.trim(0)

    def trim(self, size: int) -> bool:
        budget = min(
            self.limit, self.used + shutil.disk_usage(self.root).free - KEEP_FREE
        )
        while self.queue and (self.used + size > budget or len(self.queue) >= 5000):
            self.discard(next(iter(self.queue)))
        return self.used + size <= budget

    def discard(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        self.used -= self.queue.pop(path, 0)

    def key(self, item: dict[str, Any]) -> Path:
        sha = item.get("sha256", "")
        if not re.fullmatch("[0-9a-f]{64}", sha):
            raise Failure("invalid input checksum")
        return self.root / (self.namespace + "-" + sha)

    def copy(self, item: dict[str, Any], out: Any) -> bool:
        path = self.key(item)
        if path not in self.queue:
            return False
        try:
            with path.open("rb") as cached:
                if checksum(cached) != item["sha256"]:
                    self.discard(path)
                    return False
                cached.seek(0)
                shutil.copyfileobj(cached, out, 1024**2)
            os.utime(path, None)
            self.queue[path] = self.queue.pop(path)
            return True
        except OSError:
            out.seek(0)
            out.truncate()
            return False

    def remember(self, item: dict[str, Any], source: Path) -> None:
        size = item["size"]
        if not 0 < size <= self.limit:
            return
        path = self.key(item)
        if path in self.queue or not self.trim(size):
            return
        with tempfile.NamedTemporaryFile(
            dir=self.root, prefix=".partial-", delete=False
        ) as tmp:
            try:
                with source.open("rb") as file:
                    shutil.copyfileobj(file, tmp, 1024**2)
                tmp.flush()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        self.queue[path] = size
        self.used += size


def download_tree(api: Api, remote: str, folder: Path, strip: str = "") -> int:
    count = 0
    for item in api.call("GET", "files", query={"path": remote}, attempts=5):
        name = safe_path(item["path"])
        if strip:
            name = (
                name.relative_to(strip)
                if name != PurePosixPath(strip)
                else PurePosixPath(name.name)
            )
        target = folder / name
        if (
            target.is_file()
            and not target.is_symlink()
            and target.stat().st_size == item["size"]
        ):
            with target.open("rb") as existing:
                if (
                    checksum(existing) == item.get("sha256")
                    and (target.stat().st_mode & 0o777) == item["mode"]
                ):
                    continue
        target.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(5):
            file = None
            try:
                cache = api.cache if name.parts[0] != "jobs" else None
                with tempfile.NamedTemporaryFile(
                    dir=target.parent, delete=False
                ) as file:
                    if not cache or not cache.copy(item, file):
                        with api.open(
                            "GET", "files/content", {"path": item["path"]}, timeout=300
                        ) as response:
                            shutil.copyfileobj(response, file, 1024**2)
                if os.path.getsize(file.name) != item["size"]:
                    raise HubError(0, f"{name}: download was cut short")
                with open(file.name, "rb") as received:
                    if checksum(received) != item["sha256"]:
                        raise HubError(409, f"{name}: download checksum mismatch")
                if cache:
                    with contextlib.suppress(OSError):
                        cache.remember(item, Path(file.name))
                os.chmod(file.name, 0o600 | (item["mode"] & 0o155))
                os.utime(file.name, (item["mtime"], item["mtime"]))
                os.replace(file.name, target)
                break
            except (OSError, HubError) as error:
                if file is not None:
                    with contextlib.suppress(OSError):
                        os.unlink(file.name)
                if attempt == 4 or 400 <= getattr(error, "status", 0) < 500:
                    raise
                time.sleep(2**attempt)
        count += 1
    return count


# --- Jobs


def saved_api() -> Api:
    key = os.environ.get("GPU_POOL_KEY")
    try:
        config = json.loads((config_folder() / "config.json").read_text())
    except (FileNotFoundError, ValueError):
        config = {}
    key = key or config.get("key")
    if not key:
        raise Failure("no key yet: run `gpu-pool login`")
    return Api(os.environ.get("GPU_POOL_URL") or config.get("url", DEFAULT_URL), key)


def login(url: str) -> None:
    key = (
        getpass.getpass("Key from your invite: ")
        if sys.stdin.isatty()
        else sys.stdin.readline()
    ).strip()
    name = Api(url, key).call("GET", "status")["me"]["name"]
    config_folder().mkdir(parents=True, exist_ok=True, mode=0o700)
    path = config_folder() / "config.json"
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as file:
        json.dump({"url": url, "key": key}, file)
    print(f"logged in as {name}")


def table(rows: list[list[Any]]) -> None:
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        cells = (str(cell).ljust(width) for cell, width in zip(row, widths))
        print("  " + "  ".join(cells).rstrip())


def show_status(api: Api) -> None:
    data = api.call("GET", "status")
    jobs = {job["id"]: job for job in data["jobs"]}
    print("Machines")
    table(
        [["name", "owner", "profile", "GPU", "GB", "state", "job"]]
        + [
            [
                item["name"],
                item["owner"],
                item.get("profile", ""),
                item["gpu"],
                item["gpu_gib"],
                item["state"],
                f"{item['job']} ({jobs[item['job']]['owner']})" if item["job"] else "",
            ]
            for item in data["machines"]
        ]
    )
    queue = [job for job in data["jobs"] if job["mine"] or not job["finished"]]
    print("Jobs")
    show_jobs(queue)
    print("Credits used minus credits earned (lowest goes first)")
    table([[item["name"], item["balance"]] for item in data["people"]])


def show_jobs(queue: list[dict[str, Any]]) -> None:
    if queue:
        table(
            [["id", "owner", "state", "priority", "machine", "note"]]
            + [
                [
                    job["id"],
                    job["owner"],
                    job["state"],
                    job["priority"],
                    job["machine"] or "",
                    job.get("reason", ""),
                ]
                for job in queue
            ]
        )


def wait_json(api: Api, job: str) -> int:
    """Emit one final record, without downloading logs."""
    while True:
        info = api.call("GET", f"jobs/{job}", attempts=8)
        if info["state"] in ("done", "failed", "canceled"):
            print(json.dumps(info))
            return 0 if info["state"] == "done" else info["exit_code"] or 1
        time.sleep(2)


def placement_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--gpu-memory", type=int, default=0, metavar="GB", help="minimum VRAM"
    )
    parser.add_argument("--memory", type=float, default=2, metavar="GB", help="RAM")
    parser.add_argument("--machine", help="restrict placement to this machine")
    parser.add_argument(
        "--fastest",
        action="store_true",
        help="prefer faster benchmarked GPUs when otherwise eligible",
    )
    parser.add_argument("--gpu-name", help="case-insensitive substring of the GPU name")
    parser.add_argument(
        "--min-compute", metavar="VERSION", help="minimum compute capability, e.g. 7.5"
    )
    parser.add_argument(
        "--min-driver",
        metavar="VERSION",
        help="minimum NVIDIA driver version, e.g. 550.54.14",
    )
    parser.add_argument(
        "--priority",
        choices=("low", "normal", "high"),
        default="normal",
        help="a higher priority may interrupt another Job",
    )


def placement(args: argparse.Namespace) -> dict[str, Any]:
    return {
        **{
            key: value
            for key in ("gpu_name", "min_compute", "min_driver")
            if (value := getattr(args, key)) is not None
        },
        **({"fastest": True} if args.fastest else {}),
        "gpu_gib": args.gpu_memory,
        "memory_gib": args.memory,
        "machine": args.machine,
        "priority": args.priority,
    }


def show_plan(api: Api, args: argparse.Namespace) -> None:
    report = api.call("POST", "plan", placement(args))
    if args.json:
        print(json.dumps(report))
        return
    machines = report["machines"]
    wait = report.get("estimated_wait_seconds")
    print(
        "Estimated wait:", "insufficient history" if wait is None else f"{wait} seconds"
    )
    print(
        f"{sum(m['eligible'] for m in machines)} of {len(machines)} machines eligible, {report['queued']} Jobs queued"
    )
    table(
        [["machine", "GPU", "compute", "driver", "GPU GiB", "RAM GiB", "placement"]]
        + [
            [
                m["name"],
                m.get("gpu") or "-",
                m.get("compute_capability") or "-",
                m.get("driver") or "-",
                m["gpu_gib"],
                m["memory_gib"],
                m["reason"]
                or ("would interrupt work" if m["interrupts"] else "eligible"),
            ]
            for m in machines
        ]
    )


def follow(api: Api, job: str) -> int:
    offset, shown = 0, ""
    while True:
        part = api.call("GET", f"jobs/{job}/log", query={"offset": offset}, attempts=8)
        sys.stdout.write(part["text"])
        sys.stdout.flush()
        more = part["offset"] > offset
        offset = part["offset"]
        note = f"{part['state']}" + (
            f" on {part['machine']}" if part["machine"] else ""
        )
        if part.get("delivery") == "uploading":
            note += " (uploading results)"
        if part["reason"]:
            note += f": {part['reason']}"
        if note != shown:
            print(f"[{note}]", file=sys.stderr)
            shown = note
        if part["state"] in ("done", "failed", "canceled") and not more:
            return 0 if part["state"] == "done" else part["exit_code"] or 1
        if not more:
            time.sleep(2)


def pair(value: str) -> tuple[str, str]:
    name, found, rest = value.partition("=")
    if not (name and found):
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, got {value!r}")
    return name, rest


def run(api: Api, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="gpu-pool run")
    placement_arguments(parser)
    parser.add_argument("--cpus", type=float, default=2)
    parser.add_argument(
        "--after", metavar="JOB", help="wait for another Job to succeed"
    )
    parser.add_argument(
        "--prefer-idle",
        action="store_true",
        help="prefer idle capacity before reclaiming your machine",
    )
    parser.add_argument(
        "--array",
        metavar="FIRST-LAST",
        help="submit up to 100 jobs and print IDs in index order without waiting",
    )
    parser.add_argument("--max-hours", type=float, default=6, help="per start")
    parser.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="FOLDER",
        help="uploaded folder the Job reads at /work/FOLDER (repeatable)",
    )
    parser.add_argument(
        "--env", action="append", default=[], type=pair, metavar="NAME=VALUE"
    )
    parser.add_argument("--detach", action="store_true", help="submit and return")
    parser.add_argument("image")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    body = {
        **placement(args),
        "image": args.image,
        "command": command,
        "env": dict(args.env),
        "inputs": args.input,
        "cpus": args.cpus,
        "max_hours": args.max_hours,
        "after": args.after,
        "prefer_idle": args.prefer_idle,
    }
    if args.array is not None:
        match = re.fullmatch(r"([0-9]{1,10})-([0-9]{1,10})", args.array)
        if not match:
            parser.error("--array expects FIRST-LAST, for example 0-9")
        start, end = map(int, match.groups())
        if not start <= end <= 2**31 or end - start >= 100:
            parser.error("choose up to 100 increasing indices between 0 and 2147483648")
        ids = api.call("POST", "arrays", {**body, "start": start, "end": end})["ids"]
        print(*ids, sep="\n")
        return 0
    job = api.call("POST", "jobs", body)["id"]
    print(f"submitted {job}", file=sys.stderr)
    if args.detach:
        print(job)
        return 0
    try:
        return follow(api, job)
    except KeyboardInterrupt:
        print(f"\n{job} continues; `gpu-pool wait {job}`", file=sys.stderr)
        return 130


# --- inside a cluster pod: fetch inputs before a Job, upload its folder beside it


def job_from_environment() -> tuple[Api, str, Path]:
    job = os.environ["JOB_ID"]
    api = Api(os.environ["GPU_POOL_URL"], os.environ["JOB_TOKEN"])
    return api, job, Path("/work")


def fetch_inputs(api: Api, job: str, inputs: list[str], work: Path) -> None:
    folder = work / "jobs" / job
    folder.mkdir(parents=True, exist_ok=True)
    for name in [*inputs, f"jobs/{job}"]:
        if not download_tree(api, name, work) and name in inputs:
            raise Failure(f"missing or empty input: {name}")


def pod_fetch() -> int:
    api, job, work = job_from_environment()
    fetch_inputs(api, job, json.loads(os.environ["JOB_INPUTS"]), work)
    return 0


def pod_upload() -> int:
    api, job, work = job_from_environment()
    ending = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: ending.set())
    while True:
        last = ending.wait(60)
        try:
            upload_tree(
                api, work / "jobs" / job, f"jobs/{job}", mirror=True, final=last
            )
        except (Failure, OSError) as error:
            print(f"upload: {error}", file=sys.stderr, flush=True)
            if last:
                return 1
        if last:
            return 0


def boot_seconds() -> float:
    # Include suspend time on Linux so an old lease cannot revive on wake.
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def pod_lease() -> None:
    """Serve a permission signal to kubelet without sharing the job token."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    # As PID 1, Python ignores an unhandled SIGTERM. Kubelet waits for
    # every sidecar to exit before releasing the GPU.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    api, _, _ = job_from_environment()
    expires = 0.0

    class Probe(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response_only(200 if boot_seconds() < expires else 503)
            self.end_headers()

    def renew() -> None:
        nonlocal expires
        while True:
            sent = boot_seconds()
            try:
                lease = api.call("POST", "lease", timeout=5)
                expires = sent + min(90, lease["seconds"])
            except (Failure, ValueError, KeyError):
                pass
            time.sleep(2 if expires - sent < 10 else 8)

    with HTTPServer(("0.0.0.0", 17881), Probe) as server:
        threading.Thread(target=renew, daemon=True).start()
        server.serve_forever()


# --- lending: the service on a friend's PC. Everything a Job may do is decided
# here, not by the hub: which registries, how much memory, which networks.

INSTALLED = Path("/usr/local/bin/gpu-pool")
HELPER_CONFIG = Path("/etc/gpu-pool/helper.json")
STATE = Path("/var/lib/gpu-pool")
UNIT = Path("/etc/systemd/system/gpu-pool-helper.service")
NETWORK = "gpu-pool"
BRIDGE = "gpupool0"
SUBNET = "10.213.77.0/24"
DNS = ("1.1.1.1", "8.8.8.8")
PRIVATE_NETWORKS = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "224.0.0.0/3",
)
IMAGE = re.compile(
    r"(docker\.io|ghcr\.io|quay\.io|nvcr\.io)/[a-z0-9][A-Za-z0-9._/:@-]*"
)
# Not a user of this machine, so a Job shares nothing with anyone here.
JOB_USER = 61077
GRACE_SECONDS = 30
RESUME_AFTER_SECONDS = 300
JOB_DISK_LIMIT = 50 * GIB
KEEP_FREE = 20 * GIB
IMAGE_LIMIT = 60 * GIB


def docker(*args: str, timeout: float = 120, check: bool = True) -> str:
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode:
        raise Failure(f"docker {args[0]}: {result.stderr.strip()[-300:]}")
    return result.stdout.strip()


def image_report(container: str, image: str) -> dict[str, str]:
    """Resolve the running container's immutable ID before reading RepoDigests.

    Local images may have no registry digest. Metadata failure must not
    interrupt the actual job.
    """
    report: dict[str, str] = {}
    with contextlib.suppress(Failure, OSError, subprocess.SubprocessError, ValueError):
        identifier = docker("inspect", "-f", "{{.Image}}", container, timeout=3)
        if not re.fullmatch("sha256:[0-9a-f]{64}", identifier):
            return report
        report["image_id"] = identifier
        values = json.loads(
            docker(
                "image", "inspect", "-f", "{{json .RepoDigests}}", identifier, timeout=3
            )
        )
        if isinstance(values, list):
            repository = (
                image.partition("@")[0].partition(":")[0].removeprefix("docker.io/")
            )
            matches = set()
            for value in values:
                if not isinstance(value, str):
                    continue
                repo, _, digest = value.partition("@")
                if repo.removeprefix("docker.io/") == repository and re.fullmatch(
                    "sha256:[0-9a-f]{64}", digest
                ):
                    matches.add(digest)
            pinned = image.partition("@")[2]
            if pinned in matches:
                report["image_digest"] = pinned
            elif len(matches) == 1:
                report["image_digest"] = matches.pop()
    return report


def iptables(*args: str, check: bool = True) -> bool:
    result = subprocess.run(
        ["iptables", "-w", *args], capture_output=True, text=True, check=False
    )
    if check and result.returncode:
        raise Failure(f"iptables: {result.stderr.strip()[-300:]}")
    return result.returncode == 0


def confine_network() -> None:
    """Jobs reach public HTTPS and two public resolvers; not this machine, not
    its home network. Repeated before every Job, since Docker or a firewall tool
    may have reset the rules."""
    if not docker("network", "ls", "-q", "-f", f"name=^{NETWORK}$"):
        docker(
            "network",
            "create",
            "--driver=bridge",
            f"--subnet={SUBNET}",
            f"--opt=com.docker.network.bridge.name={BRIDGE}",
            "--opt=com.docker.network.bridge.enable_icc=false",
            NETWORK,
        )
    if not iptables("-nL", "DOCKER-USER", check=False):
        raise Failure("Docker is not using iptables, so Jobs cannot be confined")
    rules = ["-m conntrack --ctstate ESTABLISHED,RELATED -j RETURN"]
    rules += [f"-d {network} -j DROP" for network in PRIVATE_NETWORKS]
    rules += [
        f"-d {server} -p {protocol} --dport 53 -j RETURN"
        for server in DNS
        for protocol in ("udp", "tcp")
    ]
    rules += ["-p tcp --dport 443 -j RETURN", "-j DROP"]
    lines = ["*filter", ":GPU-POOL - [0:0]"]
    lines += [f"-A GPU-POOL {rule}" for rule in rules]
    # Replaces the whole chain in one step.
    result = subprocess.run(
        ["iptables-restore", "-w", "--noflush"],
        input="\n".join([*lines, "COMMIT", ""]),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise Failure(f"iptables-restore: {result.stderr.strip()[-300:]}")
    for chain, target in (("DOCKER-USER", "GPU-POOL"), ("INPUT", "DROP")):
        rule = ["-i", BRIDGE, "-j", target]
        # First in the chain, ahead of anything that accepts.
        iptables("-I", chain, "1", *rule)
        while doubled(chain, rule):
            iptables("-D", chain, "2")


def doubled(chain: str, rule: list[str]) -> bool:
    listing = subprocess.run(
        ["iptables", "-w", "-S", chain], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    return listing[2:3] == [f"-A {chain} {' '.join(rule)}"]


BENCHMARK_IMAGE = "docker.io/cupy/cupy@sha256:3366bf57364bf8a735c1b028154d5ef3807f4fbbd1bec574e4fe0b76a8b3678c"
BENCHMARK_CODE = """import json
import time
import cupy as cp

n = 2048
a = cp.ones((n, n), dtype=cp.float32)
b = cp.ones_like(a)
c = cp.empty_like(a)
def multiply():
    cp.matmul(a, b, out=c)
    cp.cuda.Stream.null.synchronize()

multiply()
if float(c[0,0]) != n:
    raise ValueError("GPU calculation failed")
scores = []
for _ in range(7):
    start = time.perf_counter()
    multiply()
    scores.append(2 * n**3 / (time.perf_counter() - start) / 1e9)
print(json.dumps({"kind":"sgemm-2048-v1","gflops":round(sorted(scores)[3],2),"measured_at":int(time.time())}))
"""


def benchmark(config: dict[str, Any]) -> dict[str, Any]:
    """Short synchronized FP32 workload without network or host mounts."""
    name = "gpu-pool-bench-" + secrets.token_hex(6)
    try:
        raw = docker(
            "run",
            "--rm",
            f"--name={name}",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=1g",
            "--cpus=1",
            "--pids-limit=256",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=256m",
            "--env=HOME=/tmp",
            f"--user={JOB_USER}:{JOB_USER}",
            gpu_device(config),
            "--entrypoint=python3",
            BENCHMARK_IMAGE,
            "-c",
            BENCHMARK_CODE,
            timeout=600,
        )
    finally:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            docker("rm", "-f", name, timeout=15, check=False)
    report = json.loads(raw.splitlines()[-1])
    if (
        not isinstance(report, dict)
        or report.get("kind") != "sgemm-2048-v1"
        or not 0 < report.get("gflops", 0) < 10000000
    ):
        raise Failure("invalid benchmark report")
    return report


def wake(name: str) -> None:
    """Send one local broadcast to a MAC configured by this user only."""
    path = config_folder() / "wake.json"
    if not path.is_file():
        raise Failure(
            f"create {path} mapping authorized machine names to MAC addresses"
        )
    addresses = json.loads(path.read_text())
    address = addresses.get(name) if isinstance(addresses, dict) else None
    if not isinstance(address, str) or not re.fullmatch(
        r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", address
    ):
        raise Failure(f"no valid MAC address for {name} in {path}")
    mac = bytes.fromhex(address.replace(":", ""))
    if mac == bytes(6) or mac[0] & 1:
        raise Failure("choose a unicast MAC address")
    packet = b"\xff" * 6 + mac * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_DONTROUTE, 1)
        sock.sendto(packet, ("255.255.255.255", 9))
    print(f"Sent local wake packet for {name}. Check status for availability.")


def gpu_busy(uuid: str, threshold: int) -> bool | None:
    """Detect local GPU use, excluding tasks under the reserved job UID."""
    try:
        index = subprocess.run(
            [
                "nvidia-smi",
                f"--id={uuid}",
                "--query-gpu=index",
                "--format=csv,noheader,nounits",
            ],
            timeout=2,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if not index.isdecimal():
            return None
        sample = subprocess.run(
            ["nvidia-smi", "pmon", "-i", index, "-s", "u", "-c", "1"],
            timeout=4,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        valid = False
        for line in sample.splitlines():
            fields = line.split()
            if len(fields) < 4 or fields[0] != index:
                continue
            if fields[1] == "-":
                valid = True
                continue
            if not fields[1].isdecimal() or not fields[3].isdecimal():
                return None
            valid = True
            if int(fields[3]) >= threshold:
                try:
                    if (Path("/proc") / fields[1]).stat().st_uid != JOB_USER:
                        return True
                except FileNotFoundError:
                    continue
        return False if valid else None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def game_running(proc: Path = Path("/proc"), games: tuple[str, ...] = ()) -> bool:
    """Steam starts every game, native or Proton, under this wrapper."""
    for cmdline in proc.glob("[0-9]*/cmdline"):
        try:
            if cmdline.stat().st_uid == JOB_USER:
                continue
            args = cmdline.read_bytes().split(b"\0")
            if b"SteamLaunch" in args or (
                games and os.path.basename(os.fsdecode(args[0])) in games
            ):
                return True
        except OSError:
            continue
    return False


def tree_size(folder: Path) -> int:
    total = 0
    for parent, _, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(parent, name)).st_size
    return total


def own(folder: Path) -> None:
    for parent, folders, names in os.walk(folder):
        for name in [".", *folders, *names]:
            os.chown(
                os.path.join(parent, name), JOB_USER, JOB_USER, follow_symlinks=False
            )


CDI_SPEC = Path("/var/run/cdi/nvidia-container-toolkit.json")


def gpu_device(config: dict[str, Any]) -> str:
    if config.get("cdi_index") is not None:
        index = int(config["cdi_index"])
        if find_gpu(index)[0] != config["gpu_uuid"]:
            raise Failure("GPU index changed, check the selected device before lending")
        return f"--device=nvidia.com/gpu={index}"
    return f"--gpus=device={config['gpu_uuid']}"


def container_command(
    spec: dict[str, Any], config: dict[str, Any], work: Path
) -> list[str]:
    """The only way a Job starts here. The spec comes from someone else."""
    if not IMAGE.fullmatch(spec["image"]):
        raise Failure("image is not from an allowed registry")
    memory = float(spec["memory_gib"])
    if memory > config["memory_gib"]:
        raise Failure("wants more memory than this machine lends")
    cpus = min(float(spec["cpus"]), float(config["cpus"]))
    environment = {
        "HOME": "/tmp",
        "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
        **{str(key): str(value) for key, value in spec["env"].items()},
        "JOB_ID": spec["id"],
        "JOB_DIR": f"/work/jobs/{spec['id']}",
    }
    command = [str(word) for word in spec["command"]]
    entry = [f"--entrypoint={command[0]}"] if command else []
    return [
        "run",
        "--detach",
        f"--name=gpu-pool-{spec['id']}",
        "--label=gpu-pool=job",
        "--pull=never",
        gpu_device(config),
        f"--user={JOB_USER}:{JOB_USER}",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        f"--memory={int(memory * 1024)}m",
        f"--memory-swap={int(memory * 1024)}m",
        f"--cpus={cpus}",
        "--pids-limit=4096",
        "--shm-size=1g",
        f"--network={NETWORK}",
        *(f"--dns={server}" for server in DNS),
        "--sysctl=net.ipv6.conf.all.disable_ipv6=1",
        "--log-opt=max-size=30m",
        "--log-driver=json-file",
        f"--volume={work}/work:/work",
        f"--volume={work}/tmp:/tmp",
        "--workdir=/work",
        *(f"--env={name}={value}" for name, value in environment.items()),
        *entry,
        spec["image"],
        *command[1:],
    ]


class Attempt(threading.Thread):
    """One Job on this machine, from download to final upload."""

    def __init__(self, helper: Helper, spec: dict[str, Any]) -> None:
        super().__init__(daemon=True)
        self.helper = helper
        self.spec = spec
        self.id = str(spec["id"])
        self.number = int(spec["attempt"])
        self.stopping = threading.Event()
        self.lease_until = 0.0
        self.running_until = 0.0
        self.completed = threading.Event()
        self.why = ""
        self.files = Api(helper.api.url, str(spec["token"]))
        if limit := helper.config.get("cache_gib"):
            with contextlib.suppress(OSError):
                self.files.cache = InputCache(
                    STATE / "cache", helper.api.url, spec["owner"], limit * GIB
                )
        self.work = STATE / "work" / self.id
        self.container = f"gpu-pool-{self.id}"

    def stop(self, why: str) -> None:
        if not self.stopping.is_set():
            self.why = why
            print(f"{self.id}: stopping: {why}", flush=True)
            self.stopping.set()

    def tell(self, action: str, body: Any = None, **extra: Any) -> Any:
        return self.helper.api.call(
            "POST",
            f"machine/jobs/{self.id}/{action}",
            body,
            query={"attempt": self.number},
            attempts=10,
            **extra,
        )

    def watchdog(self) -> None:
        # This loop is independent of long HTTP requests and disk scans.
        while not self.completed.wait(1):
            if boot_seconds() >= self.lease_until:
                self.stop("lost contact with the hub")
            expired = self.running_until and boot_seconds() >= self.running_until
            if self.stopping.is_set() or expired:
                try:
                    docker(
                        "stop",
                        "-t",
                        str(GRACE_SECONDS),
                        self.container,
                        timeout=45,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError) as error:
                    print(f"stopping {self.id}: {error}", file=sys.stderr, flush=True)

    def run(self) -> None:
        threading.Thread(target=self.watchdog, daemon=True).start()
        result: dict[str, Any] = {"interrupted": True}
        try:
            if self.helper.config.get("profile") == "laptop":
                with subprocess.Popen(
                    [
                        "systemd-inhibit",
                        "--what=idle",
                        "--why=GPU pool job",
                        "sh",
                        "-c",
                        "printf 1 && exec cat",
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                ) as inhibitor:
                    if (
                        not inhibitor.stdout
                        or not select.select([inhibitor.stdout], [], [], 5)[0]
                        or inhibitor.stdout.read(1) != b"1"
                    ):
                        inhibitor.kill()
                        raise Failure("cannot inhibit idle suspend")
                    result = self.work_through()
            else:
                result = self.work_through()
        except (Failure, OSError, subprocess.SubprocessError) as error:
            result = {"start_failed": True, "reason": str(error)}
        except Exception as error:  # noqa: BLE001 - the hub must hear about it
            result = {"start_failed": True, "reason": repr(error)}
        finally:
            self.completed.set()
            with contextlib.suppress(Exception):
                docker("rm", "-f", "-v", self.container, check=False)
            shutil.rmtree(self.work, ignore_errors=True)
        if self.stopping.is_set() and "exit_code" not in result:
            result = {"interrupted": True, "reason": self.why}
        print(f"{self.id}: {result}", flush=True)
        with contextlib.suppress(Failure):
            self.tell("finish", result)
        self.helper.done(self)

    def work_through(self) -> dict[str, Any]:
        spec, config = self.spec, self.helper.config
        shutil.rmtree(self.work, ignore_errors=True)
        for name in ("work", "tmp"):
            (self.work / name).mkdir(parents=True)
        os.chmod(self.work, 0o711)
        command = container_command(spec, config, self.work)
        confine_network()
        fetch_inputs(self.files, self.id, spec["inputs"], self.work / "work")
        own(self.work)
        self.pull(spec["image"])
        if self.stopping.is_set():
            return {"interrupted": True, "reason": self.why}
        if boot_seconds() >= self.lease_until:
            return {"interrupted": True, "reason": "lease expired before launch"}
        docker(*command)
        self.running_until = boot_seconds() + float(spec["max_hours"]) * 3600
        self.tell("running", image_report(self.container, spec["image"]))
        logs = threading.Thread(target=self.send_log, daemon=True)
        logs.start()
        problem = self.watch(self.running_until)
        if not problem and boot_seconds() >= self.running_until:
            problem = "ran longer than its max hours"
        self.completed.set()
        code = int(docker("inspect", "-f", "{{.State.ExitCode}}", self.container))
        oom = docker("inspect", "-f", "{{.State.OOMKilled}}", self.container)
        logs.join(30)
        try:
            upload_tree(
                self.files,
                self.work / "work/jobs" / self.id,
                f"jobs/{self.id}",
                mirror=True,
                final=True,
            )
        except (Failure, OSError) as error:
            return {"exit_code": code or 1, "reason": f"results incomplete: {error}"}
        if self.stopping.is_set():
            return {"interrupted": True, "reason": self.why}
        if oom == "true":
            problem = "needed more memory than it asked for"
        return {"exit_code": code or int(bool(problem)), "reason": problem}

    def pull(self, image: str) -> None:
        if docker("image", "inspect", "-f", "{{.Id}}", image, check=False):
            return
        if shutil.disk_usage(STATE).free < KEEP_FREE:
            raise Failure("this machine is low on disk space")
        process = subprocess.Popen(
            ["docker", "pull", "-q", image],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        while process.poll() is None:
            if self.stopping.wait(1):
                process.terminate()
                process.wait()
                return
        if process.returncode:
            assert process.stderr is not None
            raise Failure(f"image: {process.stderr.read().strip()[-250:]}")
        self.helper.remember_image(image)

    def watch(self, deadline: float) -> str:
        """Wait for the end, uploading progress each minute. Returns what the
        Job did wrong, if it had to be stopped for it."""
        folder = self.work / "work/jobs" / self.id
        uploaded = measured = time.monotonic()
        uploading: threading.Thread | None = None
        while True:
            state = docker("inspect", "-f", "{{.State.Running}}", self.container)
            if state != "true":
                break
            now = time.monotonic()
            problem = ""
            if boot_seconds() >= deadline:
                problem = "ran longer than its max hours"
            elif now - measured > 30:
                measured = now
                if tree_size(self.work) > JOB_DISK_LIMIT:
                    problem = f"wrote more than {JOB_DISK_LIMIT // GIB} GB"
                elif shutil.disk_usage(STATE).free < KEEP_FREE / 2:
                    self.stop("the machine ran low on disk space")
            if problem or self.stopping.is_set():
                docker("stop", "-t", str(GRACE_SECONDS), self.container, timeout=90)
                if uploading:
                    uploading.join(600)
                return problem
            if now - uploaded > 60 and not (uploading and uploading.is_alive()):
                uploaded = now
                uploading = threading.Thread(
                    target=self.save, args=(folder,), daemon=True
                )
                uploading.start()
            self.stopping.wait(1)
        if uploading:
            uploading.join(600)
        return ""

    def save(self, folder: Path) -> None:
        try:
            upload_tree(self.files, folder, f"jobs/{self.id}", mirror=True)
        except (Failure, OSError) as error:
            print(f"{self.id}: progress not saved: {error}", flush=True)

    def send_log(self) -> None:
        size = self.log_chunk(b"", None)
        process = subprocess.Popen(
            ["docker", "logs", "-f", self.container],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        assert process.stdout is not None
        while True:
            data = process.stdout.read1(256 * 1024)  # type: ignore[attr-defined]
            if not data:
                return
            size = self.log_chunk(data, size)
            time.sleep(1)

    def log_chunk(self, data: bytes, offset: int | None) -> int:
        query: dict[str, Any] = {"attempt": self.number}
        if offset is not None:
            query["offset"] = offset
        try:
            return self.helper.api.call(
                "POST",
                f"machine/jobs/{self.id}/log",
                query=query,
                data=data,
                attempts=5,
            )["size"]
        except Failure:
            return offset or 0


def lending_hours(value: str) -> tuple[int, int]:
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise argparse.ArgumentTypeError("use HH:MM-HH:MM in local time")
    start, end = (int(part[:2]) * 60 + int(part[3:]) for part in value.split("-"))
    if start == end:
        raise argparse.ArgumentTypeError("the start and end must differ")
    return start, end


def available(hours: tuple[int, int] | None, now: time.struct_time) -> bool:
    if not hours:
        return True
    start, end = hours
    minute = now.tm_hour * 60 + now.tm_min
    return start <= minute < end if start < end else minute >= start or minute < end


def gpu_readings(uuid: str) -> dict[str, Any]:
    """Read the selected device only. Older drivers omit some columns."""
    columns = [
        ("temperature.gpu", "temperature_c", float),
        ("power.draw", "power_w", float),
        ("utilization.gpu", "utilization_pct", int),
        ("memory.free", "free_vram_mib", int),
        ("driver_version", "driver", str),
        ("compute_cap", "compute_capability", str),
    ]
    for fields in (columns, columns[:-1]):
        query = ",".join(item[0] for item in fields)
        try:
            result = subprocess.run(
                [
                    "nvidia-smi",
                    f"--id={uuid}",
                    f"--query-gpu={query}",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            return {}
        if result.returncode:
            continue
        values = result.stdout.strip().split(",")
        if len(values) != len(fields):
            return {}
        sample: dict[str, Any] = {}
        for (_, key, convert), value in zip(fields, values):
            raw = value.strip()
            if not re.fullmatch(r"[0-9]+(?:[.][0-9]+)*", raw):
                continue
            with contextlib.suppress(ValueError):
                sample[key] = convert(raw)
        return sample
    return {}


def battery_ready(supplies: Path = Path("/sys/class/power_supply")) -> bool:
    """An explicit battery guard requires a readable system battery."""
    found = False
    try:
        for path in supplies.iterdir():
            if (path / "type").read_text().strip() != "Battery":
                continue
            if (path / "scope").exists() and (
                path / "scope"
            ).read_text().strip() == "Device":
                continue
            if (path / "status").read_text().strip() not in (
                "Charging",
                "Full",
                "Not charging",
            ):
                return False
            found = True
    except OSError:
        return False
    return found


def laptop_ready(supplies: Path = Path("/sys/class/power_supply")) -> str:
    try:
        if not any(
            (path / "type").read_text().strip() in ("Mains", "USB", "USB_C", "USB_PD")
            and (path / "online").read_text().strip() == "1"
            for path in supplies.iterdir()
        ) or not battery_ready(supplies):
            return "waiting for AC power"
        session = subprocess.check_output(
            ["loginctl", "show-seat", "seat0", "-p", "ActiveSession", "--value"],
            text=True,
            timeout=2,
        ).strip()
        if not session.isalnum():
            return "no active local session"
        hint = subprocess.check_output(
            ["loginctl", "show-session", session, "-p", "IdleHint", "--value"],
            text=True,
            timeout=2,
        ).strip()
        if hint != "yes":
            return "waiting for local session to idle"
    except (OSError, subprocess.SubprocessError):
        return "power or session state unavailable"
    return ""


def laptop_delay(hour: int) -> int:
    return 60 if hour >= 22 or hour < 7 else 180


def guard_reason(config: dict[str, Any], stats: dict[str, Any]) -> str:
    if config.get("pause_on_battery") and not battery_ready():
        return "on battery or battery status unavailable"
    for setting, field, label in (
        ("max_temp", "temperature_c", "temperature"),
        ("max_power", "power_w", "power"),
    ):
        if config.get(setting) is not None:
            if field not in stats:
                return f"GPU {label} unavailable"
            if stats[field] >= config[setting]:
                return f"GPU {label} reached owner limit"
    return ""


class Helper:
    def __init__(self) -> None:
        self.config = json.loads(HELPER_CONFIG.read_text())
        self.api = Api(self.config["url"], self.config["key"])
        self.lock = threading.Lock()
        self.attempt: Attempt | None = None
        self.paused = "starting"
        self.telemetry: dict[str, Any] = {}
        self.ending = threading.Event()

    def done(self, attempt: Attempt) -> None:
        with self.lock:
            if self.attempt is attempt:
                self.attempt = None

    def remember_image(self, image: str) -> None:
        """Remove the oldest images we pulled once they use too much disk."""
        path = STATE / "images.json"
        try:
            images = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            images = []
        images = [item for item in images if item != image] + [image]
        while len(images) > 1:
            sizes = [
                int(
                    docker("image", "inspect", "-f", "{{.Size}}", item, check=False)
                    or 0
                )
                for item in images
            ]
            if sum(sizes) <= IMAGE_LIMIT:
                break
            docker("image", "rm", images.pop(0), check=False)
        path.write_text(json.dumps(images))

    def watch_owner(self) -> None:
        last_game = float("-inf")
        ready_since: float | None = None
        lending = False
        cooldown = 0.0
        monitor = any(
            self.config.get(name) for name in ("telemetry", "max_temp", "max_power")
        )
        while not self.ending.is_set():
            now = time.monotonic()
            game = game_running(games=self.config.get("games", ()))
            if game:
                last_game = now
            laptop = self.config.get("profile") == "laptop"
            unavailable = laptop_ready() if laptop else ""
            stats = (
                gpu_readings(self.config["gpu_uuid"])
                if monitor and not unavailable
                else {}
            )
            guard = unavailable or guard_reason(self.config, stats)
            if self.config.get("gpu_busy") and not guard and not game:
                busy = gpu_busy(self.config["gpu_uuid"], self.config["gpu_busy"])
                if busy is None:
                    guard = "local GPU activity unavailable"
                elif busy:
                    guard = "local GPU in use"
            if guard and not unavailable:
                cooldown = now + 60
            if laptop:
                if guard or game:
                    ready_since = None
                    lending = False
                elif not lending:
                    if ready_since is None:
                        ready_since = now
                    lending = now - ready_since >= laptop_delay(
                        time.localtime().tm_hour
                    )
                    if not lending:
                        guard = "waiting for sustained idle on AC"
            paused = STATE / "paused"
            try:
                until = float(paused.read_text() or "inf")
            except FileNotFoundError:
                until = 0
            except ValueError:
                until = float("inf")
            if until > time.time():
                reason = "paused by its owner"
            elif not available(self.config.get("hours"), time.localtime()):
                reason = "outside lending hours"
            elif guard:
                reason = guard
            elif now < cooldown:
                reason = "waiting a minute after automatic pause"
            elif game:
                reason = "its owner is gaming"
            elif now - last_game < RESUME_AFTER_SECONDS:
                reason = "its owner just stopped gaming"
            else:
                reason = ""
            self.paused = reason or ("draining" if (STATE / "drain").exists() else "")
            with self.lock:
                attempt = self.attempt
            if reason and attempt:
                attempt.stop(reason)
            line = reason or (
                f"running {attempt.id} for {attempt.spec['owner']} ({attempt.spec['image']})"
                if attempt
                else self.paused or "ready for Jobs"
            )
            (STATE / "current").write_text(line + "\n")
            if self.config.get("telemetry"):
                report = {
                    "measured_at": int(time.time()),
                    **stats,
                    "gpu_total_mib": self.config.get("gpu_total_mib"),
                }
                self.telemetry = {
                    k: v
                    for k, v in report.items()
                    if v is not None and k != "measured_at"
                }
                (STATE / "sensors.tmp").write_text(json.dumps(report))
                (STATE / "sensors.tmp").replace(STATE / "sensors.json")
            else:
                (STATE / "sensors.json").unlink(missing_ok=True)
            self.ending.wait(3)

    def serve(self) -> None:
        for sub in ("work",):
            (STATE / sub).mkdir(parents=True, exist_ok=True)
        leftovers = docker("ps", "-aq", "-f", "label=gpu-pool=job", check=False).split()
        if leftovers:
            docker("rm", "-f", "-v", *leftovers, check=False)
        for folder in (STATE / "work").iterdir():
            shutil.rmtree(folder, ignore_errors=True)
        signal.signal(signal.SIGTERM, lambda *_: self.ending.set())
        threading.Thread(target=self.watch_owner, daemon=True).start()
        if self.config.get("release_key"):
            threading.Thread(
                target=update_service, args=(self.ending,), daemon=True
            ).start()
        poller = threading.Thread(target=self.poll_forever, daemon=True)
        poller.start()
        self.ending.wait()
        with self.lock:
            attempt = self.attempt
        if attempt:
            attempt.stop("the machine is shutting down")
            attempt.join(100)

    def poll_forever(self) -> None:
        delay = 1.0
        while not self.ending.is_set():
            with self.lock:
                attempt = self.attempt
            updating = update_requested()
            if updating and not attempt:
                with contextlib.suppress(FileNotFoundError):
                    replace_file(
                        STATE / "update-ready",
                        (
                            (STATE / "updating").read_text()
                            + ":"
                            + str(self.config.get("release_serial"))
                        ).encode(),
                        0o600,
                    )
            body = {
                "version": VERSION,
                "profile": self.config.get("profile", "desktop"),
                "paused": "updating" if updating else self.paused,
                "accepts": self.config.get("accepts"),
                "memory_gib": self.config["memory_gib"],
                "jobs": [{"id": attempt.id, "attempt": attempt.number}]
                if attempt
                else [],
            }
            if self.config.get("telemetry"):
                body["telemetry"] = self.telemetry
            if self.config.get("benchmark"):
                body["benchmark"] = self.config["benchmark"]
            sent = boot_seconds()
            try:
                orders = self.api.call(
                    "POST",
                    "machine/poll",
                    body,
                    query={"wait": 3 if self.config.get("telemetry") else 10},
                    timeout=40,
                )
                delay = 1.0
            except HubError as error:
                print(f"hub: {error}", flush=True)
                if attempt and error.status in (401, 403, 410, 426):
                    attempt.stop("machine authorization ended")
                self.ending.wait(delay)
                delay = min(60.0, delay * 2)
                continue
            deadline = sent + min(90, orders.get("lease_seconds", 0))
            if attempt and boot_seconds() < attempt.lease_until:
                attempt.lease_until = deadline
            self.obey(orders, deadline)

    def obey(self, orders: dict[str, Any], deadline: float) -> None:
        with self.lock:
            attempt = self.attempt
        for order in orders.get("stop", []):
            if attempt and order["id"] == attempt.id:
                attempt.stop(str(order.get("reason", "")))
        for spec in orders.get("start", []):
            if (
                attempt
                or self.paused
                or update_requested()
                or self.ending.is_set()
                or boot_seconds() >= deadline
            ):
                break
            if not re.fullmatch(r"[a-z]{8}", str(spec.get("id"))):
                continue
            accepts = self.config.get("accepts")
            if accepts is not None and spec["owner"] not in (
                *accepts,
                self.config["owner"],
            ):
                continue
            attempt = Attempt(self, spec)
            attempt.lease_until = deadline
            with self.lock:
                self.attempt = attempt
            print(f"{attempt.id}: for {spec['owner']}: {spec['image']}", flush=True)
            attempt.start()
        if orders.get("stop") and not orders.get("start"):
            # The Job is winding down; do not spin on the same order.
            self.ending.wait(2)


UNIT_TEXT = """[Unit]
Description=Run GPU pool Jobs for friends
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
ExecStart=/usr/bin/env python3 -u /usr/local/bin/gpu-pool _helper
Environment=HOME=/root
Restart=always
RestartSec=5
# Saving a Job's work at shutdown.
TimeoutStopSec=120
KillMode=mixed

[Install]
WantedBy=multi-user.target
"""


def sudo_self(action: str, data: str | None = None) -> None:
    result = subprocess.run(
        ["sudo", sys.executable, os.path.abspath(__file__), action],
        input=data,
        text=True,
        check=False,
    )
    if result.returncode:
        raise Failure("that did not work; see above")


def find_gpu(index: int = 0) -> tuple[str, str, int]:
    try:
        line = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=uuid,name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()[index]
    except (OSError, subprocess.CalledProcessError, IndexError):
        raise Failure("nvidia-smi does not work; install or fix the driver") from None
    uuid, name, memory = (part.strip() for part in line.split(","))
    return uuid, name.replace("NVIDIA ", ""), int(memory)


def lend(api: Api, argv: list[str]) -> None:
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        raise Failure("lending needs Linux with systemd for now")
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / GIB
    cores = os.cpu_count() or 2
    host = re.sub(r"[^a-z0-9]+", "-", socket.gethostname().lower()).strip("-")
    parser = argparse.ArgumentParser(
        prog="gpu-pool lend",
        description="Runs friends' Jobs in containers that cannot reach your files "
        "or your home network. Your own Jobs always come first here. The people "
        "running the pool could still misuse a GPU driver bug, so join only a "
        "pool of people you trust.",
    )
    parser.add_argument("--name", default=host[:24], help=f"default {host[:24]}")
    parser.add_argument(
        "--memory",
        type=float,
        default=round(total / 2),
        metavar="GB",
        help="RAM to lend",
    )
    parser.add_argument("--cpus", type=float, default=max(1, cores // 2))
    parser.add_argument(
        "--cache-gib",
        type=int,
        default=0,
        metavar="N",
        help="retain up to N GiB of verified input files on this PC between jobs (default off)",
    )
    parser.add_argument(
        "--accept", metavar="NAMES", help="only these people, separated by commas"
    )
    parser.add_argument(
        "--profile", choices=("server", "desktop", "laptop"), default="desktop"
    )
    parser.add_argument(
        "--hours",
        type=lending_hours,
        metavar="HH:MM-HH:MM",
        help="local lending hours, including overnight",
    )
    parser.add_argument("--gpu", type=int, default=0, help="GPU index from nvidia-smi")
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="pull pinned CuPy image and share a short FP32 throughput measurement",
    )
    parser.add_argument(
        "--pause-on-gpu-use",
        type=int,
        metavar="PERCENT",
        help="pause when a local non-job process reaches this GPU SM load (requires nvidia-smi pmon)",
    )
    parser.add_argument(
        "--pause-on-process",
        action="append",
        default=[],
        metavar="NAME",
        help="pause for this Linux executable name, repeatable",
    )
    parser.add_argument(
        "--telemetry",
        action="store_true",
        help="share GPU temperature, power, load, free VRAM, driver and compute capability with the pool",
    )
    parser.add_argument(
        "--max-temp", type=int, metavar="CELSIUS", help="pause at this GPU temperature"
    )
    parser.add_argument(
        "--max-power",
        type=float,
        metavar="WATTS",
        help="pause at this measured draw without changing the GPU power cap",
    )
    parser.add_argument(
        "--pause-on-battery",
        action="store_true",
        help="pause on battery or if Linux cannot read the system battery",
    )
    parser.add_argument(
        "--auto-update",
        type=Path,
        metavar="PUBKEY",
        help="enable idle-only signed updates pinned to this trusted Ed25519 public key",
    )
    args = parser.parse_args(argv)
    if (
        args.gpu < 0
        or not 0.25 <= args.memory <= total
        or not 0.25 <= args.cpus <= cores
    ):
        parser.error(
            "choose an available GPU and positive resources within this PC's limits"
        )
    if args.max_temp is not None and not 1 <= args.max_temp <= 125:
        parser.error("--max-temp must be between 1 and 125 degrees Celsius")
    if args.max_power is not None and not 0 < args.max_power <= 10000:
        parser.error("--max-power must be positive and at most 10000 watts")
    if args.profile == "laptop" and args.max_temp is None:
        args.max_temp = 80
    if args.pause_on_gpu_use is not None and not 1 <= args.pause_on_gpu_use <= 100:
        parser.error("--pause-on-gpu-use must be 1–100")
    if any(not n or "/" in n for n in args.pause_on_process):
        parser.error("supply executable names without paths")
    uuid, gpu, mib = find_gpu(args.gpu)
    gib = round(mib / 1024)
    if args.cache_gib < 0:
        parser.error("--cache-gib cannot be negative")
    owner = api.call("GET", "status")["me"]["name"]
    accepts = None
    if args.accept is not None:
        accepts = [name.strip() for name in args.accept.split(",") if name.strip()]
    print(f"{gpu}, {gib} GB, as {args.name}: up to {args.memory:g} GB of RAM and")
    print(f"{args.cpus:g} CPUs, for {', '.join(accepts) if accepts else 'everyone'}")
    public_key = release_key(args.auto_update) if args.auto_update else ""
    if public_key:
        if not shutil.which("systemd-run"):
            raise Failure("signed updates need systemd-run")
        signed_release(api.url, public_key, 0, Path(__file__))
    sudo_self("_check")
    config = {
        "release_key": public_key,
        "url": api.url,
        "name": args.name,
        "owner": owner,
        "gpu_uuid": uuid,
        "cdi_index": args.gpu if CDI_SPEC.is_file() else None,
        "gpu_busy": args.pause_on_gpu_use,
        "gpu_total_mib": mib,
        "games": args.pause_on_process,
        "benchmark": None,
        "hours": args.hours,
        "profile": args.profile,
        "telemetry": args.telemetry,
        "max_temp": args.max_temp,
        "max_power": args.max_power,
        "pause_on_battery": args.pause_on_battery,
        "memory_gib": args.memory,
        "cpus": args.cpus,
        "accepts": accepts,
        "cache_gib": args.cache_gib,
    }
    if args.benchmark:
        if args.profile == "laptop" and (reason := laptop_ready()):
            raise Failure("cannot benchmark an unavailable laptop: " + reason)
        if STATE.exists() and (STATE / "current").read_text().strip() != "draining":
            raise Failure("drain the helper before benchmarking")
        result = subprocess.run(
            ["sudo", sys.executable, os.path.abspath(__file__), "_benchmark"],
            input=json.dumps({"gpu_uuid": uuid, "cdi_index": config["cdi_index"]}),
            text=True,
            stdout=subprocess.PIPE,
            check=True,
        )
        config["benchmark"] = json.loads(result.stdout)
        print(config["benchmark"]["gflops"], "GFLOP/s")
    if STATE.exists():
        sudo_self("_upgrade", json.dumps(config))
        return
    machine = api.call(
        "POST", "machines", {"name": args.name, "gpu": gpu, "gpu_gib": gib}
    )
    config["key"] = machine["key"]
    try:
        sudo_self("_install", json.dumps(config))
    except Failure:
        print(
            f"registration exists; retry gpu-pool unlend --name {args.name}",
            file=sys.stderr,
        )
        raise
    print("Lending. `gpu-pool pause` whenever you want the GPU to yourself; Steam")
    print("games pause it by themselves. `gpu-pool machine` shows what runs.")


def check_host() -> None:
    """As root, before anything is registered or installed."""
    for tool in ("docker", "iptables"):
        if not shutil.which(tool):
            raise Failure(f"{tool} is not installed")
    docker("info")
    if (
        not CDI_SPEC.is_file()
        and "nvidia" not in docker("info", "-f", "{{json .Runtimes}}")
        and not list(Path("/etc/cdi").glob("*"))
    ):
        raise Failure(
            "Docker cannot use the GPU: install nvidia-container-toolkit, run "
            "`sudo nvidia-ctk runtime configure --runtime=docker` and restart Docker"
        )
    if "rootless" in docker("info", "-f", "{{.SecurityOptions}}"):
        raise Failure("rootless Docker is not supported")
    confine_network()


def replace_file(path: Path, data: bytes, mode: int) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        try:
            temp.write(data)
            temp.flush()
            os.fchmod(temp.fileno(), mode)
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def release_bytes(url: str, suffix: str, limit: int) -> bytes:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            raise Failure("unexpected release redirect")

    if not url.startswith("https://"):
        raise Failure("release downloads require HTTPS")
    request = urllib.request.Request(
        url.rstrip("/") + "/gpu-pool" + suffix,
        headers={"User-Agent": f"gpu-pool/{VERSION}"},
    )
    with urllib.request.build_opener(NoRedirect).open(request, timeout=20) as response:
        data = response.read(limit + 1)
    if not data or len(data) > limit:
        raise Failure("invalid release download length")
    return data


def release_key(path: Path) -> str:
    # Only a single key from the owner is trusted, never an allowed-signers
    # file or key provided by the server with the update.
    fields = path.read_text().split()
    if (
        len(fields) < 2
        or fields[0] != "ssh-ed25519"
        or not re.fullmatch("[A-Za-z0-9+/=]+", fields[1])
    ):
        raise Failure("provide the trusted OpenSSH Ed25519 public key")
    return " ".join(fields[:2])


def signed_release(
    url: str, public_key: str, serial: int, local: Path | None = None
) -> tuple[int, bytes]:
    manifest = release_bytes(url, ".release.json", 2048)
    signature = release_bytes(url, ".release.json.sig", 4096)
    with tempfile.TemporaryDirectory() as directory:
        signers = Path(directory) / "signers"
        sig = Path(directory) / "release.sig"
        signers.write_text("gpu-pool " + public_key + "\n")
        sig.write_bytes(signature)
        check = subprocess.run(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(signers),
                "-I",
                "gpu-pool",
                "-n",
                "gpu-pool-release",
                "-s",
                str(sig),
            ],
            input=manifest,
            capture_output=True,
            timeout=15,
            check=False,
        )
        if check.returncode:
            raise Failure("GPU pool release signature rejected")
    metadata = json.loads(manifest)
    version = metadata["serial"]
    if type(version) is not int or version < max(1, serial):
        raise Failure("invalid or older GPU pool release")
    if version == serial and local is None:
        return version, b""
    data = local.read_bytes() if local else release_bytes(url, "", 1024 * 1024)
    if (
        len(data) != metadata["size"]
        or hashlib.sha256(data).hexdigest() != metadata["sha256"]
    ):
        raise Failure("helper does not match signed release")
    compile(data, "gpu-pool", "exec")
    return version, data


def update_requested() -> bool:
    try:
        return (STATE / "updating").stat().st_mtime > time.time() - 120
    except FileNotFoundError:
        return False


def update_service(stop: threading.Event) -> None:
    # The transient service outlives the restart of the helper, so it can
    # restore the original files on startup failure.
    delay = 300
    while not stop.wait(delay):
        delay = 6 * 3600
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                [
                    "systemd-run",
                    "--unit=gpu-pool-update",
                    "--collect",
                    "--property=RuntimeMaxSec=240",
                    sys.executable,
                    str(INSTALLED),
                    "_update",
                ],
                check=True,
                timeout=20,
            )


def apply_update() -> None:
    config_data = HELPER_CONFIG.read_bytes()
    config = json.loads(config_data)
    if not config.get("release_key"):
        return
    serial, data = signed_release(
        config["url"], config["release_key"], config["release_serial"]
    )
    if not data:
        return
    # Only the polling loop can acknowledge that no job is running. A
    # fresh random marker ensures an earlier acknowledgement cannot count.
    marker = STATE / "updating"
    ready = STATE / "update-ready"
    nonce = secrets.token_hex(16)
    replace_file(marker, nonce.encode(), 0o600)
    try:
        for _ in range(35):
            if ready.exists() and ready.read_text() == nonce + ":" + str(
                config["release_serial"]
            ):
                break
            time.sleep(1)
        else:
            print("helper busy or offline, deferring update")
            return
        if config_data != HELPER_CONFIG.read_bytes() or not update_requested():
            return
        previous = INSTALLED.read_bytes()
        config["release_serial"] = serial
        try:
            replace_file(INSTALLED, data, 0o755)
            replace_file(HELPER_CONFIG, json.dumps(config).encode(), 0o600)
            ready.unlink(missing_ok=True)
            subprocess.run(["systemctl", "restart", UNIT.name], timeout=35, check=True)
            for _ in range(20):
                if ready.exists() and ready.read_text() == nonce + ":" + str(
                    config["release_serial"]
                ):
                    print(f"activated signed GPU pool helper release {serial}")
                    return
                time.sleep(1)
            raise Failure("new helper did not start")
        except (Failure, OSError, subprocess.SubprocessError):
            replace_file(INSTALLED, previous, 0o755)
            replace_file(HELPER_CONFIG, config_data, 0o600)
            subprocess.run(["systemctl", "restart", UNIT.name], check=False)
            raise
    finally:
        marker.unlink(missing_ok=True)
        ready.unlink(missing_ok=True)


def install(upgrade: bool = False) -> None:
    config = json.load(sys.stdin)
    if upgrade:
        if update_requested():
            raise Failure("an update is in progress")
        if not HELPER_CONFIG.exists():
            raise Failure("no helper is installed")
        if (
            not (STATE / "drain").exists()
            or not (STATE / "current").exists()
            or (STATE / "current").read_text().strip() != "draining"
        ):
            raise Failure(
                "run gpu-pool drain and wait until gpu-pool machine reports draining"
            )
        old = json.loads(HELPER_CONFIG.read_text())
        if config and any(
            old[key] != config[key] for key in ("name", "url", "owner", "gpu_uuid")
        ):
            raise Failure("unlend before changing the hub, machine, owner or GPU")
        config = {**old, **config}
    source = Path(__file__).resolve()
    candidate = source.read_bytes()
    if config.get("release_key"):
        version, candidate = signed_release(
            config["url"],
            config["release_key"],
            config.get("release_serial", 0),
            source,
        )
        config["release_serial"] = version
    HELPER_CONFIG.parent.mkdir(mode=0o700, exist_ok=True)
    STATE.mkdir(mode=0o755, exist_ok=True)
    files = {
        INSTALLED: (candidate, 0o755),
        HELPER_CONFIG: (json.dumps(config).encode(), 0o600),
        UNIT: (UNIT_TEXT.encode(), 0o644),
    }
    previous = {path: path.read_bytes() for path in files if path.exists()}
    try:
        for path, (data, mode) in files.items():
            replace_file(path, data, mode)
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "enable", "-q", UNIT.name], check=True)
        subprocess.run(["systemctl", "restart", UNIT.name], check=True)
        subprocess.run(["systemctl", "is-active", "-q", UNIT.name], check=True)
    except (OSError, subprocess.CalledProcessError):
        if upgrade:
            for path, data in previous.items():
                replace_file(path, data, files[path][1])
            subprocess.run(["systemctl", "daemon-reload"], check=False)
            subprocess.run(["systemctl", "restart", UNIT.name], check=False)
        raise
    if upgrade:
        print("upgraded; use gpu-pool resume to accept Jobs")


def uninstall() -> None:
    if update_requested():
        raise Failure("an update is in progress")
    subprocess.run(["systemctl", "disable", "--now", UNIT.name], check=True)
    with contextlib.suppress(FileNotFoundError, ValueError):
        for image in json.loads((STATE / "images.json").read_text()):
            docker("image", "rm", image, check=False)
    docker("network", "rm", NETWORK, check=False)
    iptables("-D", "DOCKER-USER", "-i", BRIDGE, "-j", "GPU-POOL", check=False)
    iptables("-D", "INPUT", "-i", BRIDGE, "-j", "DROP", check=False)
    iptables("-F", "GPU-POOL", check=False)
    iptables("-X", "GPU-POOL", check=False)
    UNIT.unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], check=False)
    shutil.rmtree(STATE, ignore_errors=True)
    shutil.rmtree(HELPER_CONFIG.parent, ignore_errors=True)
    INSTALLED.unlink(missing_ok=True)


def machine_name() -> str:
    result = subprocess.run(
        ["sudo", "cat", str(HELPER_CONFIG)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise Failure("this machine is not lending")
    return json.loads(result.stdout)["name"]


def pause(on: bool, minutes: int | None = None, drain: bool = False) -> None:
    if not STATE.exists():
        raise Failure("this machine is not lending")
    if os.geteuid():
        return sudo_self("_pause" if on else "_resume", json.dumps([minutes, drain]))
    if drain:
        (STATE / "drain").touch()
        print("draining; use resume to accept Jobs again")
    elif on:
        (STATE / "paused").write_text(
            str(time.time() + minutes * 60) if minutes else ""
        )
        print("paused; a running Job gets 30 seconds to save")
    else:
        (STATE / "paused").unlink(missing_ok=True)
        (STATE / "drain").unlink(missing_ok=True)
        print("resuming; a running game still keeps Jobs away")
    return None


# --- command line

HIDDEN = {
    "_fetch": pod_fetch,
    "_lease": pod_lease,
    "_upload": pod_upload,
    "_helper": lambda: Helper().serve(),
    "_update": apply_update,
    "_check": check_host,
    "_benchmark": lambda: print(json.dumps(benchmark(json.load(sys.stdin)))),
    "_install": install,
    "_upgrade": lambda: install(upgrade=True),
    "_uninstall": uninstall,
    "_pause": lambda: pause(True, *json.load(sys.stdin)),
    "_resume": lambda: pause(False),
}


def main(argv: list[str]) -> int:
    if argv[:1] and argv[0] in HIDDEN:
        return HIDDEN[argv[0]]() or 0  # type: ignore[operator]
    parser = argparse.ArgumentParser(
        prog="gpu-pool",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="action", required=True, metavar="COMMAND")
    commands.add_parser("login").add_argument("--url", default=DEFAULT_URL)
    commands.add_parser("upgrade")
    verify = commands.add_parser("verify")
    verify.add_argument("--key", type=Path, required=True)
    verify.add_argument("--url", default=DEFAULT_URL)
    verify.add_argument("--file", type=Path, default=Path(__file__))
    commands.add_parser("wake").add_argument("name")
    bench = commands.add_parser("benchmark").add_mutually_exclusive_group(required=True)
    bench.add_argument("--local", action="store_true")
    bench.add_argument("--print-code", action="store_true")
    commands.add_parser("pause").add_argument("--minutes", type=int)
    commands.add_parser("unlend").add_argument(
        "--name", help="retry remote removal after uninstall"
    )
    local = commands.add_parser("machine")
    local.add_argument("--watch", action="store_true")
    local.add_argument("--json", action="store_true")
    for action in ("drain", "resume", "run", "lend"):
        commands.add_parser(action)
    for action in (
        "status",
        "plan",
        "jobs",
        "wait",
        "inspect",
        "attempts",
        "checkpoints",
        "rerun",
        "logs",
        "cancel",
    ):
        sub = commands.add_parser(action)
        if action not in ("logs", "cancel"):
            sub.add_argument(
                "--json",
                action="store_true",
                help="emit one machine-readable JSON document",
            )
        if action == "plan":
            placement_arguments(sub)
        elif action == "jobs":
            sub.add_argument("--mine", action="store_true")
        elif action != "status":
            sub.add_argument("job")
        if action == "checkpoints":
            sub.add_argument(
                "--restore-previous",
                action="store_true",
                help="swap current and previous on an inactive Job",
            )
    put = commands.add_parser("put")
    put.add_argument("local", type=Path)
    put.add_argument("remote")
    get = commands.add_parser("get")
    get.add_argument("remote")
    get.add_argument("local", type=Path)
    commands.add_parser("ls").add_argument("remote", nargs="?", default="")
    commands.add_parser("rm").add_argument("remote")
    # Their options are parsed later, so that "--" survives.
    if argv[:1] == ["run"]:
        return run(
            Api("", "") if argv[1:2] in (["--help"], ["-h"]) else saved_api(), argv[1:]
        )
    if argv[:1] == ["lend"]:
        lend(Api("", "") if "--help" in argv or "-h" in argv else saved_api(), argv[1:])
        return 0
    args = parser.parse_args(argv)
    if args.action == "login":
        login(args.url)
        return 0
    if args.action in ("pause", "resume", "drain"):
        minutes = getattr(args, "minutes", None)
        if minutes is not None and not 1 <= minutes <= 525600:
            parser.error("choose 1 to 525600 minutes")
        pause(args.action != "resume", minutes, args.action == "drain")
        return 0
    if args.action == "verify":
        version, _ = signed_release(args.url, release_key(args.key), 0, args.file)
        print(f"Verified GPU pool release {version}")
        return 0
    if args.action == "benchmark":
        if args.print_code:
            print(BENCHMARK_CODE)
            return 0
        return subprocess.run(
            [sys.executable, "-c", BENCHMARK_CODE], check=False
        ).returncode
    if args.action == "wake":
        wake(args.name)
        return 0
    if args.action == "upgrade":
        sudo_self("_check")
        sudo_self("_upgrade", "{}")
        return 0
    if args.action == "machine":
        if not STATE.exists():
            raise Failure("this machine is not lending")
        while True:
            status = (STATE / "current").read_text().strip()
            report = {}
            with contextlib.suppress(FileNotFoundError):
                report = json.loads((STATE / "sensors.json").read_text())
            if args.json:
                print(json.dumps({"status": status, "telemetry": report}), flush=True)
            else:
                print(status, flush=True)
                if report:
                    print(
                        "  " + "  ".join(f"{k}={v}" for k, v in report.items()),
                        flush=True,
                    )
            if not args.watch:
                return 0
            time.sleep(3)
    api = saved_api()
    if args.action == "status":
        if args.json:
            print(json.dumps(api.call("GET", "status")))
        else:
            show_status(api)
    elif args.action == "plan":
        show_plan(api, args)
    elif args.action == "jobs":
        jobs = [
            job
            for job in api.call("GET", "status")["jobs"]
            if not args.mine or job["mine"]
        ]
        if args.json:
            print(json.dumps(jobs))
        else:
            show_jobs(jobs)
    elif args.action in ("inspect", "attempts", "checkpoints"):
        path = f"jobs/{args.job}"
        if args.action != "inspect":
            path += f"/{args.action}"
        if args.action == "checkpoints" and args.restore_previous:
            result = api.call("POST", path, {"generation": "previous"})
        else:
            result = api.call("GET", path)
        print(json.dumps(result, indent=None if args.json else 2))
    elif args.action == "rerun":
        result = api.call("POST", f"jobs/{args.job}/rerun")
        print(json.dumps(result) if args.json else result["id"])
    elif args.action == "wait":
        return wait_json(api, args.job) if args.json else follow(api, args.job)
    elif args.action == "logs":
        offset = 0
        while True:
            part = api.call("GET", f"jobs/{args.job}/log", query={"offset": offset})
            if part["offset"] == offset:
                break
            sys.stdout.write(part["text"])
            offset = part["offset"]
    elif args.action == "cancel":
        api.call("DELETE", f"jobs/{args.job}")
    elif args.action == "put":
        if not args.local.is_dir():
            raise Failure(f"{args.local} is not a directory")
        remote = safe_path(args.remote).as_posix()
        print(f"uploaded {upload_tree(api, args.local, remote)} file(s)")
    elif args.action == "get":
        remote = safe_path(args.remote).as_posix()
        print(f"downloaded {download_tree(api, remote, args.local, remote)} file(s)")
    elif args.action == "ls":
        for item in api.call("GET", "files", query={"path": args.remote}):
            print(f"{item['size']:>14,}  {item['path']}")
    elif args.action == "rm":
        remote = safe_path(args.remote).as_posix()
        api.call("DELETE", "files", query={"path": remote})
    elif args.action == "unlend":
        name = args.name or machine_name()
        if not re.fullmatch("[a-z][a-z0-9-]{1,23}", name):
            raise Failure("invalid machine name")
        if not args.name:
            sudo_self("_uninstall")
            print("local helper uninstalled")
        try:
            api.call("DELETE", f"machines/{name}")
        except HubError as error:
            if error.status != 404:
                raise Failure(
                    f"remote removal failed: {error}; retry gpu-pool unlend --name {name}"
                ) from error
        print(f"{name} removed from the hub")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Failure as failure:
        print(f"gpu-pool: {failure}", file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except BrokenPipeError:
        raise SystemExit(0) from None
