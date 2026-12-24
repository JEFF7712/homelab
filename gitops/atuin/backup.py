"""Publish a checked online snapshot of the Atuin server database."""

from __future__ import annotations

import datetime as dt
import gzip
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path


def backup(database: Path, destination: Path) -> Path:
    """Retain fourteen days only after a complete, validated snapshot is published."""
    if not database.is_file():
        raise FileNotFoundError(f"Atuin database {database} does not exist")
    destination.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    archive = destination / f"atuin-{stamp}.db.gz"
    deadline = time.monotonic() + 300

    def progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError("SQLite online backup exceeded five minutes")

    with tempfile.TemporaryDirectory() as temporary:
        snapshot = Path(temporary) / "atuin.db"
        with (
            sqlite3.connect(f"file:{database}?mode=ro", uri=True) as source,
            sqlite3.connect(snapshot) as target,
        ):
            source.backup(target, pages=256, progress=progress)
            result = target.execute("PRAGMA integrity_check").fetchall()
            if result != [("ok",)]:
                raise RuntimeError(f"Backup integrity failed: {result}")
        pending = archive.with_suffix(".tmp")
        try:
            with snapshot.open("rb") as raw, gzip.open(pending, "wb") as output:
                shutil.copyfileobj(raw, output)
            # Reading it back checks gzip framing and truncation.
            with gzip.open(pending, "rb") as check:
                if check.read(16) != b"SQLite format 3\x00":
                    raise RuntimeError("Backup archive is not a SQLite database")
                while check.read(1024 * 1024):
                    pass
            os.replace(pending, archive)
        finally:
            pending.unlink(missing_ok=True)
    cutoff = time.time() - 14 * 86400
    for previous in destination.glob("atuin-*.db.gz"):
        if previous != archive and previous.stat().st_mtime < cutoff:
            previous.unlink()
    print(f"Published checked Atuin backup: {archive.name}")
    return archive


if __name__ == "__main__":
    backup(Path("/data/atuin.db"), Path("/dumps/atuin"))
