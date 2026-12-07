"""Which song to analyse next, and where timelines live.

Songs the director asks for while they play (or are up next) jump the
queue and run at any hour. Batch songs (posted nightly from the prepared
playlists) wait for the batch window, so the GPU, CPU and NFS reads stay
off the evening and the 00:00-02:00 backup window. Pure logic plus small
JSON files; no torch.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from timeline import SCHEMA_VERSION

# A song that failed this many times is not tried again until it is asked
# for on demand.
MAX_FAILURES = 2


def parse_window(spec: str) -> tuple[int, int]:
    """ "2-10" means 02:00 up to 10:00 local time; "22-6" wraps midnight."""
    start, end = (int(part) for part in spec.split("-", 1))
    if not (0 <= start <= 23 and 0 <= end <= 24) or start == end:
        raise ValueError(f"bad batch window {spec!r}")
    return start, end


def in_window(hour: int, window: tuple[int, int]) -> bool:
    start, end = window
    return start <= hour < end if start < end else hour >= start or hour < end


def library_path(root: Path, relative: str) -> Path | None:
    """The file for a library-relative (or Navidrome-absolute) path, or None
    when it would leave the library."""
    candidate = PurePosixPath(relative)
    if candidate.is_absolute():
        try:
            candidate = candidate.relative_to(PurePosixPath(root.as_posix()))
        except ValueError:
            return None
    if not candidate.parts or ".." in candidate.parts:
        return None
    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root.resolve()):
        return None
    return resolved


def relative_key(root: Path, path: Path) -> str:
    return path.relative_to(root.resolve()).as_posix()


def store_name(relative: str) -> str:
    """The timeline's file name. It carries the schema version, so a song
    analysed by an older analyzer counts as not done and is analysed again
    (its old file is removed when the new one is saved)."""
    return f"{_key(relative)}.v{SCHEMA_VERSION}.json"


def _key(relative: str) -> str:
    return hashlib.sha256(relative.encode()).hexdigest()[:32]


@dataclass
class Status:
    queued_now: int
    queued_batch: int
    done: int
    failed: int
    current: str | None


class Store:
    """Timelines on disk, plus the batch queue and failure counts."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._now: deque[str] = deque()
        self._batch: deque[str] = deque(self._load("queue.json", []))
        self._failures: dict[str, int] = self._load("failures.json", {})
        self.current: str | None = None

    def _load(self, name: str, default: Any) -> Any:
        try:
            return json.loads((self.directory / name).read_text())
        except (OSError, ValueError):
            return default

    def _save(self, name: str, value: Any) -> None:
        path = self.directory / name
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value))
        temporary.replace(path)

    def timeline(self, relative: str) -> dict[str, Any] | None:
        try:
            return json.loads((self.directory / store_name(relative)).read_text())
        except (OSError, ValueError):
            return None

    def has(self, relative: str) -> bool:
        return (self.directory / store_name(relative)).is_file()

    def save(self, relative: str, timeline: dict[str, Any]) -> None:
        with self._lock:
            self._save(store_name(relative), timeline)
            for old in self.directory.glob(f"{_key(relative)}.*json"):
                if old.name != store_name(relative):
                    old.unlink(missing_ok=True)
            self._failures.pop(relative, None)
            self._save("failures.json", self._failures)

    def fail(self, relative: str) -> None:
        with self._lock:
            self._failures[relative] = self._failures.get(relative, 0) + 1
            self._save("failures.json", self._failures)

    def ask_now(self, relative: str) -> None:
        """Queue a song first, whatever the hour; on-demand clears failures."""
        with self._lock:
            self._failures.pop(relative, None)
            if relative != self.current and relative not in self._now:
                self._now.append(relative)

    def ask_batch(self, paths: list[str]) -> int:
        with self._lock:
            known = set(self._batch) | set(self._now)
            added = [
                p
                for p in dict.fromkeys(paths)
                if p not in known
                and not self.has(p)
                and self._failures.get(p, 0) < MAX_FAILURES
            ]
            self._batch.extend(added)
            self._save("queue.json", list(self._batch))
            return len(added)

    def next(self, batch_open: bool) -> str | None:
        """The next song to analyse: on-demand first, batch only in its
        window; songs already done are skipped."""
        with self._lock:
            while self._now:
                relative = self._now.popleft()
                if not self.has(relative):
                    self.current = relative
                    return relative
            while batch_open and self._batch:
                relative = self._batch.popleft()
                self._save("queue.json", list(self._batch))
                if (
                    not self.has(relative)
                    and self._failures.get(relative, 0) < MAX_FAILURES
                ):
                    self.current = relative
                    return relative
            self.current = None
            return None

    def status(self) -> Status:
        with self._lock:
            done = sum(1 for _ in self.directory.glob(f"*.v{SCHEMA_VERSION}.json"))
            return Status(
                queued_now=len(self._now),
                queued_batch=len(self._batch),
                done=done,
                failed=sum(1 for n in self._failures.values() if n >= MAX_FAILURES),
                current=self.current,
            )
