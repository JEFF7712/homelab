"""Online SQLite backup and immutable file snapshots. Never overwrite a live hub."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path


def verify(db: sqlite3.Connection) -> None:
    if db.execute("pragma integrity_check").fetchone() != ("ok",):
        raise RuntimeError("SQLite integrity check failed")
    db.execute("select id from jobs limit 1")


def contents(db: sqlite3.Connection) -> list[tuple[str, int, str]]:
    return db.execute(
        "select distinct blob,size,sha256 from entries where generation in ('','previous')"
    ).fetchall()


def copy(source: Path, target: Path, size: int, expected: str) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        with source.open("rb") as reader, tmp.open("wb") as writer:
            digest = hashlib.sha256()
            while block := reader.read(1024**2):
                digest.update(block)
                writer.write(block)
            if writer.tell() != size or (expected and digest.hexdigest() != expected):
                raise RuntimeError("artifact integrity check failed")
            writer.flush()
            os.fsync(writer.fileno())
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def snapshot(data: Path, archive: Path, now: int) -> None:
    # Use a local scratch file. WAL locking on the NFS archive is unnecessary.
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "hub.db"
        with (
            contextlib.closing(
                sqlite3.connect(f"file:{data}/hub.db?mode=ro", uri=True)
            ) as src,
            contextlib.closing(sqlite3.connect(path)) as db,
        ):
            src.backup(db)
            db.execute("pragma journal_mode=delete")
            verify(db)
            for name, size, sha in contents(db):
                target = archive / name
                if not target.is_file() or target.stat().st_size != size:
                    copy(data / name, target, size, sha)
        copy(path, archive / f"{now}.db", path.stat().st_size, "")
    # Only expire snapshots we own after publishing a complete replacement.
    keep = set()
    days = set()
    for file in sorted(archive.glob("*.db"), reverse=True):
        if not file.stem.isdecimal():
            continue
        stamp = int(file.stem)
        day = stamp // 86400
        if stamp < now - 86400 and (day in days or stamp < now - 30 * 86400):
            file.unlink()
            continue
        days.add(day)
        with contextlib.closing(
            sqlite3.connect(f"file:{file}?immutable=1", uri=True)
        ) as db:
            keep.update(name for name, _, _ in contents(db))
    for root in ("objects", "files"):
        for item in (archive / root).rglob("*"):
            if item.is_file() and item.relative_to(archive).as_posix() not in keep:
                item.unlink()
    print(f"Published {now}.db with {len(keep)} retained files")


def restore(snapshot: Path, destination: Path) -> None:
    if destination.exists():
        raise FileExistsError("restore requires a new directory")
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        root = Path(work) / "restore"
        root.mkdir(mode=0o700)
        shutil.copyfile(snapshot, root / "hub.db")
        with contextlib.closing(sqlite3.connect(root / "hub.db")) as db:
            verify(db)
            for name, size, sha in contents(db):
                if Path(name).is_absolute() or ".." in Path(name).parts:
                    raise ValueError("invalid artifact path")
                copy(snapshot.parent / name, root / name, size, sha)
            # An old snapshot cannot establish current credentials or live leases.
            with db:
                db.execute("delete from uploads")
                db.execute("delete from garbage")
                db.execute(
                    "delete from entries where generation not in ('','previous')"
                )
                for table in ("keys", "invites"):
                    db.execute(f"delete from {table}")
                db.execute("delete from meta where key='secret'")
                db.execute("update machines set key_hash=null,last_seen=0")
                db.execute(
                    "update jobs set state='failed',finished=?,reason='restored backup; verify prior work before rerun' where state in ('queued','starting','running')",
                    (time.time(),),
                )
        root.rename(destination)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--restore", nargs=2, type=Path, metavar=("SNAPSHOT", "DEST"))
    args = parser.parse_args()
    if args.restore:
        restore(*args.restore)
    else:
        snapshot(Path("/data"), Path("/archive"), int(time.time()))
