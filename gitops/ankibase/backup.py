"""Publish a checked snapshot of the AnkiBase data volume."""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

SQLITE_MAGIC = b"SQLite format 3\x00"
SIDECARS = ("-wal", "-shm", "-journal")
SKIP_DIRECTORIES = {"backups", ".pages", ".venv"}
LOCK_WAIT_SECONDS = 30


def _sqlite_database(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def _without_sidecars(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return None if info.name.endswith(SIDECARS) else info


def _unicase(left: str, right: str) -> int:
    left, right = left.casefold(), right.casefold()
    return (left > right) - (left < right)


def _snapshot_sqlite(source: Path, target: Path, deadline: float) -> None:
    def progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError("SQLite online backup exceeded thirty minutes")

    origin = sqlite3.connect(source, timeout=LOCK_WAIT_SECONDS)
    snapshot = sqlite3.connect(target)
    # Anki indexes text with its own case-folding collation; integrity_check
    # cannot verify those indexes without it.
    snapshot.create_collation("unicase", _unicase)
    try:
        try:
            origin.execute("SELECT count(*) FROM sqlite_master").fetchall()
        except sqlite3.OperationalError as error:
            if "locked" not in str(error):
                raise
            # Anki's sync server keeps media.db in exclusive locking mode while
            # it runs, so no other connection can read it. Copy the file and
            # its WAL instead; the integrity check below rejects a torn copy.
            snapshot.close()
            shutil.copy2(source, target)
            wal = source.with_name(source.name + "-wal")
            if wal.exists():
                shutil.copy2(wal, target.with_name(target.name + "-wal"))
            snapshot = sqlite3.connect(target)
            snapshot.create_collation("unicase", _unicase)
        else:
            origin.backup(snapshot, pages=256, progress=progress)
        result = snapshot.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise RuntimeError(f"Backup integrity failed for {source.name}: {result}")
        snapshot.execute("PRAGMA journal_mode=DELETE")
        snapshot.commit()
    finally:
        snapshot.close()
        origin.close()


def backup(data: Path, destination: Path) -> Path:
    """Retain seven days only after a complete, validated archive is published."""
    if not data.is_dir():
        raise FileNotFoundError(f"AnkiBase data directory {data} does not exist")
    destination.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    archive = destination / f"ankibase-{stamp}.tar.gz"
    deadline = time.monotonic() + 1800

    with tempfile.TemporaryDirectory() as temporary:
        staging = Path(temporary) / "data"
        staging.mkdir()
        for source in sorted(data.rglob("*")):
            relative = source.relative_to(data)
            if any(part in SKIP_DIRECTORIES for part in relative.parts):
                continue
            if source.name.endswith(SIDECARS):
                continue
            target = staging / relative
            if source.is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(os.readlink(source))
            elif source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif time.monotonic() > deadline:
                raise TimeoutError("AnkiBase backup exceeded thirty minutes")
            elif _sqlite_database(source):
                target.parent.mkdir(parents=True, exist_ok=True)
                _snapshot_sqlite(source, target, deadline)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        pending = archive.with_suffix(".tmp")
        try:
            with tarfile.open(pending, "w:gz") as output:
                output.add(staging, arcname="data", filter=_without_sidecars)
            with tarfile.open(pending, "r:gz") as check:
                names = check.getnames()
                if "data/ankibase.db" not in names:
                    raise RuntimeError(
                        "Backup archive is incomplete: missing data/ankibase.db"
                    )
                # Reading every file checks gzip/truncation, not just tar headers.
                for member in check:
                    if member.isfile():
                        stream = check.extractfile(member)
                        assert stream is not None
                        while stream.read(1024 * 1024):
                            pass
            os.replace(pending, archive)
        finally:
            pending.unlink(missing_ok=True)
    cutoff = time.time() - 7 * 86400
    for previous in destination.glob("ankibase-*.tar.gz"):
        if previous != archive and previous.stat().st_mtime < cutoff:
            previous.unlink()
    print(f"Published checked AnkiBase backup: {archive.name}")
    return archive


if __name__ == "__main__":
    backup(Path("/data"), Path("/dumps/ankibase"))
