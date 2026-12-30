"""A terminal notebook over GPU Pool jobs. There is no listener or live kernel."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gitops/gpu-hub/app"))
import gpu_pool_cli as pool  # noqa: E402  # pyright: ignore[reportMissingImports]

MACHINES = ("homelab-04", "homelab-05")
STATE = "notebook.json"
LIMIT = 1024**2

# Sent as an argument to Python inside the job. The client never evaluates
# cells or loads Python objects from previous attempts.
RUNNER = r"""
import json, os, shutil, sys
from pathlib import Path

job = os.environ["JOB_ID"]
out = Path(os.environ["JOB_DIR"])
previous = Path("jobs") / sys.argv[1] if sys.argv[1] else None
record = out / "notebook.json"
files = out / "files"
resuming = record.exists()
if resuming or previous:
    saved = json.loads((record if resuming else previous / record.name).read_bytes())
    if saved["job"] != (job if resuming else previous.name):
        raise ValueError("wrong notebook checkpoint")
    if resuming and saved["complete"]:
        print("Recovered completed cell")
        sys.exit(0)
    if not resuming and not saved["complete"]:
        raise ValueError("prior cell did not finish")
    state = saved["state"]
else:
    state = {}
if not resuming and previous and (previous / "files").is_dir():
    shutil.copytree(previous / "files", files, dirs_exist_ok=True)
files.mkdir(exist_ok=True)

def validate(value):
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            validate(item)
    elif type(value) is list:
        for item in value:
            validate(item)
    elif value is not None and type(value) not in (int, float, bool, str):
        raise TypeError("state needs JSON values with string dictionary keys")

def save(complete):
    state = cell["state"]
    if type(state) is not dict:
        raise TypeError("state must be a dictionary")
    validate(state)
    data = json.dumps({"job": job, "complete": complete, "state": state}, allow_nan=False).encode()
    if len(data) > 1048576:
        raise ValueError("notebook state exceeds 1 MiB; use files for large data")
    tmp = record.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(record)

cell = {"__name__": "__main__", "state": state, "files": files,
        "previous": previous, "resuming": resuming, "checkpoint": lambda: save(False)}
exec(compile(sys.argv[2], "<cell>", "exec"), cell)
save(True)
"""

HELP = """Type Python, then :run to submit and follow, or :send to submit and return.
:wait follows a pending job. Ctrl-C leaves it running. :cancel requests cancellation.
:status shows the pending or last job. :logs replays output. :history lists job IDs.
:discard skips a terminal cell without adopting its results.
:clear discards unsubmitted lines. :quit closes the client. :help shows this text.
Only state (JSON dictionary) and files (Path) carry into the next successful cell."""


class Notebook:
    def __init__(
        self,
        api: pool.Api,
        path: Path,
        machine: str | None = None,
        image: str | None = None,
        memory: float = 1.0,
        hours: float = 1.0,
    ) -> None:
        self.api = api
        self.path = path
        self.memory = memory
        self.hours = hours
        status = api.call("GET", "status")
        if path.exists():
            self.session = json.loads(path.read_text())
            if (
                self.session["hub"] != api.url
                or self.session["user"] != status["me"]["name"]
            ):
                raise pool.Failure("session belongs to another hub or account")
            if (machine and machine != self.session["machine"]) or (
                image and image != self.session["image"]
            ):
                raise pool.Failure("machine or image changed; use a new session name")
        else:
            if not machine or not image:
                raise pool.Failure("new sessions need --machine and --image")
            self.session = {
                "hub": api.url,
                "user": status["me"]["name"],
                "image": image,
                "machine": machine,
                "head": None,
                "pending": None,
                "history": [],
            }
        self.check_machine(status)
        self.save()

    def check_machine(self, status: dict[str, Any]) -> None:
        target = self.session["machine"]
        if target not in MACHINES or not any(
            m["name"] == target and m["kind"] == "cluster" for m in status["machines"]
        ):
            raise pool.Failure(
                "choose an available trusted cluster node: homelab-04 or homelab-05"
            )

    def save(self) -> None:
        with tempfile.NamedTemporaryFile(
            dir=self.path.parent, mode="w", delete=False
        ) as tmp:
            try:
                json.dump(self.session, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def submit(self, source: str) -> str:
        session = self.session
        if session["pending"]:
            raise pool.Failure("use :wait or :cancel before starting another cell")
        if not source.strip() or len(source.encode()) > 32768:
            raise pool.Failure("enter a nonempty cell of up to 32 KiB")
        self.check_machine(self.api.call("GET", "status"))
        previous = session["head"]
        job = self.api.call(
            "POST",
            "jobs",
            {
                "machine": session["machine"],
                "image": session["image"],
                "command": ["python", "-u", "-c", RUNNER, previous or "", source],
                "memory_gib": self.memory,
                "max_hours": self.hours,
                "inputs": [f"jobs/{previous}"] if previous else [],
            },
        )["id"]
        print(f"Submitted {job}", flush=True)
        session["pending"] = job
        session["history"].append(job)
        self.save()
        return job

    def current(self) -> str:
        if not self.session["history"]:
            raise pool.Failure("no jobs yet")
        return self.session["history"][-1]

    def cancel(self) -> None:
        job = self.session["pending"]
        if not job:
            raise pool.Failure("no pending job")
        self.api.call("DELETE", f"jobs/{job}")

    def discard(self) -> None:
        job = self.session["pending"]
        if not job:
            raise pool.Failure("no pending job")
        if self.api.call("GET", f"jobs/{job}")["state"] not in (
            "failed",
            "done",
            "canceled",
        ):
            raise pool.Failure("job is still active")
        self.session["pending"] = None
        self.save()

    def verify(self, job: str) -> None:
        query = {"path": f"jobs/{job}/{STATE}"}
        items = self.api.call("GET", "files", query=query)
        if (
            len(items) != 1
            or items[0]["path"] != query["path"]
            or items[0]["size"] > LIMIT
        ):
            raise pool.Failure("missing or oversized cell state")
        with self.api.open("GET", "files/content", query) as response:
            data = response.read(LIMIT + 1)
        if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != items[0]["sha256"]:
            raise pool.Failure("cell state checksum mismatch")
        record = json.loads(data)
        if (
            not isinstance(record, dict)
            or record.get("job") != job
            or record.get("complete") is not True
            or not isinstance(record.get("state"), dict)
        ):
            raise pool.Failure("incomplete cell checkpoint")

    def wait(self) -> None:
        job = self.session["pending"]
        if not job:
            raise pool.Failure("no pending job")
        pool.follow(self.api, job)
        row = self.api.call("GET", f"jobs/{job}")
        if row["state"] == "done":
            if (
                row["machine"] != self.session["machine"]
                or row["delivery"] != "verified"
            ):
                raise pool.Failure("unexpected machine or unverified results")
            self.verify(job)
            self.session["head"] = job
        elif row["state"] not in ("failed", "canceled"):
            raise pool.Failure("job is still active")
        self.session["pending"] = None
        self.save()

    def logs(self) -> None:
        job = self.current()
        offset = 0
        while True:
            chunk = self.api.call("GET", f"jobs/{job}/log", query={"offset": offset})
            if chunk["offset"] == offset:
                return
            sys.stdout.write(chunk["text"])
            offset = chunk["offset"]


def interact(book: Notebook) -> None:
    lines: list[str] = []
    print(HELP)
    if book.session["pending"]:
        print(f"Pending {book.current()}. Use :wait or :cancel.")
    while True:
        try:
            line = input("... " if lines else "gpu> ")
            if not line.startswith(":"):
                lines.append(line)
                continue
            command = line.strip()
            if command == ":quit":
                return
            if command == ":clear":
                lines.clear()
            elif command in (":send", ":run"):
                book.submit("\n".join(lines))
                lines.clear()
                if command == ":run":
                    book.wait()
            elif command == ":wait":
                book.wait()
            elif command == ":cancel":
                book.cancel()
                book.wait()
            elif command == ":discard":
                book.discard()
            elif command == ":logs":
                book.logs()
            elif command == ":status":
                print(
                    json.dumps(book.api.call("GET", f"jobs/{book.current()}"), indent=2)
                )
            elif command == ":history":
                for job in book.session["history"]:
                    print(job, "(saved)" if job == book.session["head"] else "")
            else:
                print(HELP)
        except EOFError:
            return
        except KeyboardInterrupt:
            print("\nCheck :status before resubmitting. Pending jobs continue.")
        except (pool.Failure, OSError, ValueError) as error:
            print(error, file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session")
    parser.add_argument("--machine", choices=MACHINES)
    parser.add_argument("--image", help="public image containing python")
    parser.add_argument("--memory", type=float, default=1, help="RAM in GiB per cell")
    parser.add_argument("--max-hours", type=float, default=1, help="per attempt")
    args = parser.parse_args()
    if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", args.session):
        parser.error("use 1-64 letters, digits, underscores or dashes")
    try:
        api = pool.saved_api()
        folder = pool.config_folder() / "notebooks"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / (args.session + ".json")
        with path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise pool.Failure("session already open") from error
            interact(
                Notebook(
                    api, path, args.machine, args.image, args.memory, args.max_hours
                )
            )
        return 0
    except (pool.Failure, OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
