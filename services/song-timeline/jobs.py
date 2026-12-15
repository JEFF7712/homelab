"""Which song to analyse next, and where timelines and event streams live.

Songs the director asks for while they play (or are up next) jump the
queue and run at any hour. Batch songs (posted nightly from the prepared
playlists) wait for the batch window, so the GPU, CPU and NFS reads stay
off the evening and the 00:00-02:00 backup window. A song is done when it
has a timeline and an events file (eventstreams.py); batch songs that only
lack events wait in a backfill queue behind songs with no timeline. A
song asked for rich (the rich tier: songs a director is working on) is done
only when its events come from the slower RoFormer separation
(eventstreams.RICH_SIX). Events files carry their drum grooves
(groove.py), added when saved and, for files written before the current
GROOVE_VERSION, on their first read. Pure logic plus small JSON files; no
torch.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import groove
from eventstreams import EVENTS_VERSION, RICH_SIX
from timeline import SCHEMA_VERSION

# A song that failed this many times is not tried again until it is asked
# for on demand.
MAX_FAILURES = 2
# A claimed song whose worker never reports back (the Job died mid-song)
# counts as a failure after this long, so a song that kills the worker
# cannot claim the GPU forever. A song takes 2-3 minutes; a long song in the
# rich tier (BS-RoFormer at 1.2x its length) about 16.
CLAIM_LEASE_SECONDS = 45 * 60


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


def events_name(relative: str) -> str:
    """The events file beside the timeline; its own version, so a new event
    format backfills without re-running the timeline."""
    return f"{_key(relative)}.events.v{EVENTS_VERSION}.json"


def _key(relative: str) -> str:
    return hashlib.sha256(relative.encode()).hexdigest()[:32]


@dataclass
class Status:
    queued_now: int
    queued_batch: int
    queued_backfill: int
    done: int
    events_done: int
    failed: int
    current: str | None


class Store:
    """Timelines on disk, plus the batch queue and failure counts."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # Kept on disk like the batch queues: a server restart (the node's
        # nightly deploy) dropped eleven queued rich songs on 2026-12-15.
        self._now: deque[str] = deque(self._load("now.json", []))
        self._batch: deque[str] = deque(self._load("queue.json", []))
        self._backfill: deque[str] = deque(self._load("backfill.json", []))
        self._failures: dict[str, int] = self._load("failures.json", {})
        # Songs asked for rich, and those whose stored events are rich.
        self._rich: set[str] = set(self._load("rich.json", []))
        self._rich_done: set[str] = set(self._load("rich_done.json", []))
        self.current: str | None = None
        self._claimed_at = 0.0
        # Counted once: globbing thousands of files over NFS on every
        # /status call took over ten seconds.
        self._done = sum(1 for _ in directory.glob(f"*[0-9a-f].v{SCHEMA_VERSION}.json"))
        self._events_done = sum(
            1 for _ in directory.glob(f"*.events.v{EVENTS_VERSION}.json")
        )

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

    def events(self, relative: str) -> dict[str, Any] | None:
        try:
            found = json.loads((self.directory / events_name(relative)).read_text())
        except (OSError, ValueError):
            return None
        if found.get("groove") != groove.GROOVE_VERSION:
            timeline = self.timeline(relative)
            if timeline is not None:
                found = groove.add(found, timeline)
                with self._lock:
                    if self.has_events(relative):
                        self._save(events_name(relative), found)
        return found

    def has_events(self, relative: str) -> bool:
        return (self.directory / events_name(relative)).is_file()

    def done(self, relative: str) -> bool:
        return (
            self.has(relative)
            and self.has_events(relative)
            and (relative not in self._rich or relative in self._rich_done)
        )

    def rich(self, relative: str) -> bool:
        """Whether the song's events should use the rich separation."""
        with self._lock:
            return relative in self._rich

    def _want_rich(self, relative: str) -> None:
        if relative not in self._rich:
            self._rich.add(relative)
            self._save("rich.json", sorted(self._rich))

    def save(
        self,
        relative: str,
        timeline: dict[str, Any] | None,
        events: dict[str, Any] | None = None,
    ) -> None:
        """Store a worker's result: a new timeline, events, or both. Files
        from older schema or event versions are removed."""
        with self._lock:
            if timeline is not None:
                if not self.has(relative):
                    self._done += 1
                self._save(store_name(relative), timeline)
                # Older timelines: <key>.json (schema 1) and <key>.v<n>.json;
                # the events file beside them stays.
                for old in self.directory.glob(f"{_key(relative)}.*json"):
                    if old.name != store_name(relative) and ".events." not in old.name:
                        old.unlink(missing_ok=True)
            if events is not None:
                known = timeline if timeline is not None else self.timeline(relative)
                if known is not None:
                    events = groove.add(events, known)
                if not self.has_events(relative):
                    self._events_done += 1
                self._save(events_name(relative), events)
                made_rich = (events.get("separation") or {}).get("six") == RICH_SIX
                if made_rich != (relative in self._rich_done):
                    if made_rich:
                        self._rich_done.add(relative)
                    else:
                        self._rich_done.discard(relative)
                    self._save("rich_done.json", sorted(self._rich_done))
                for old in self.directory.glob(f"{_key(relative)}.events.v*.json"):
                    if old.name != events_name(relative):
                        old.unlink(missing_ok=True)
            self._failures.pop(relative, None)
            self._save("failures.json", self._failures)
            if relative == self.current:
                self.current = None

    def fail(self, relative: str) -> None:
        with self._lock:
            self._failures[relative] = self._failures.get(relative, 0) + 1
            self._save("failures.json", self._failures)
            if relative == self.current:
                self.current = None

    def claim(self, batch_open: bool, now: float) -> str | None:
        """next() for a worker in another pod: one song out at a time, and a
        claim whose worker never reported back counts as failed after the
        lease."""
        with self._lock:
            stale = self.current
            if stale is not None and now - self._claimed_at < CLAIM_LEASE_SECONDS:
                return None
        if stale is not None:
            self.fail(stale)
        relative = self.next(batch_open)
        self._claimed_at = now
        return relative

    def pending(self, batch_open: bool) -> bool:
        """Whether a worker has anything to do now."""
        with self._lock:
            return bool(
                self.current
                or self._now
                or (batch_open and (self._batch or self._backfill))
            )

    def ask_now(self, relative: str, rich: bool = False) -> None:
        """Queue a song first, whatever the hour; on-demand clears failures."""
        with self._lock:
            if rich:
                self._want_rich(relative)
            self._failures.pop(relative, None)
            if relative != self.current and relative not in self._now:
                self._now.append(relative)
                self._save("now.json", list(self._now))

    def ask_batch(self, paths: list[str], rich: bool = False) -> int:
        """Queue songs for the batch window: those without a timeline first,
        then (backfill) those that only lack events, or rich events."""
        with self._lock:
            if rich:
                for p in paths:
                    self._want_rich(p)
            known = set(self._batch) | set(self._now) | set(self._backfill)
            added = 0
            for p in dict.fromkeys(paths):
                if p in known or self._failures.get(p, 0) >= MAX_FAILURES:
                    continue
                if not self.has(p):
                    self._batch.append(p)
                elif not self.done(p):
                    self._backfill.append(p)
                else:
                    continue
                added += 1
            self._save("queue.json", list(self._batch))
            self._save("backfill.json", list(self._backfill))
            return added

    def next(self, batch_open: bool) -> str | None:
        """The next song to analyse: on-demand first, batch only in its
        window; songs already done are skipped."""
        with self._lock:
            while self._now:
                relative = self._now.popleft()
                self._save("now.json", list(self._now))
                if not self.done(relative):
                    self.current = relative
                    return relative
            for queue, name in (
                (self._batch, "queue.json"),
                (self._backfill, "backfill.json"),
            ):
                while batch_open and queue:
                    relative = queue.popleft()
                    self._save(name, list(queue))
                    if (
                        not self.done(relative)
                        and self._failures.get(relative, 0) < MAX_FAILURES
                    ):
                        self.current = relative
                        return relative
            self.current = None
            return None

    def status(self) -> Status:
        with self._lock:
            return Status(
                queued_now=len(self._now),
                queued_batch=len(self._batch),
                queued_backfill=len(self._backfill),
                done=self._done,
                events_done=self._events_done,
                failed=sum(1 for n in self._failures.values() if n >= MAX_FAILURES),
                current=self.current,
            )
