"""Encrypted GPU snapshots. Plaintext scratch stays local to the backup pod."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

import backup


def run(*args: str) -> None:
    subprocess.run([os.environ.get("RESTIC_BIN", "/tools/restic"), *args], check=True)


def check_file(root: Path, name: str, size: int, digest: str) -> Path:
    path = root / name
    if (
        not name.startswith(("objects/", "files/"))
        or ".." in Path(name).parts
        or not path.resolve().is_relative_to(root.resolve())
        or path.is_symlink()
        or not path.is_file()
    ):
        raise ValueError("invalid snapshot object")
    with path.open("rb") as handle:
        if path.stat().st_size != size or (
            digest and hashlib.file_digest(handle, "sha256").hexdigest() != digest
        ):
            raise RuntimeError("snapshot object failed verification")
    return path


def publish(source: Path, scratch: Path) -> None:
    repo = Path(os.environ["RESTIC_REPOSITORY"])
    if not (repo / "config").exists():
        run("init")
    dbfile = scratch / "hub.db"
    listing = scratch / "manifest"
    with (
        contextlib.closing(
            sqlite3.connect(f"file:{source}/hub.db?mode=ro", uri=True)
        ) as live,
        contextlib.closing(sqlite3.connect(dbfile)) as db,
    ):
        live.backup(db)
        db.execute("pragma journal_mode=delete")
        backup.verify(db)
        with listing.open("wb") as f:
            f.write(os.fsencode(dbfile) + b"\0")
            for entry in backup.contents(db):
                f.write(os.fsencode(check_file(source, *entry)) + b"\0")
    run("backup", "--host", "gpu-hub", "--files-from-raw", str(listing))
    dbfile.unlink()
    # Exercise actual restore on every run. Probe one rotating object without
    # requiring space for the entire pool on the host.
    drill(scratch, source)
    if time.gmtime().tm_hour == 6:
        run("check", "--read-data")
        run(
            "forget",
            "--group-by",
            "host",
            "--keep-hourly",
            "24",
            "--keep-daily",
            "30",
            "--prune",
        )


def drill(scratch: Path, source: Path) -> None:
    dbfile = scratch / "hub.db"
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        run("restore", "latest", "--target", tmp, "--include", str(dbfile), "--verify")
        with contextlib.closing(
            sqlite3.connect(Path(tmp) / dbfile.relative_to("/"))
        ) as db:
            backup.verify(db)
            entries = sorted(backup.contents(db))
            if entries:
                name, size, digest = entries[int(time.time() // 3600) % len(entries)]
                if (
                    not name.startswith(("objects/", "files/"))
                    or ".." in Path(name).parts
                ):
                    raise ValueError("invalid snapshot object")
                process = [
                    os.environ.get("RESTIC_BIN", "/tools/restic"),
                    "dump",
                    "latest",
                    str(source / name),
                ]
                with subprocess.Popen(process, stdout=subprocess.PIPE) as proc:
                    assert proc.stdout is not None
                    h = hashlib.sha256()
                    total = 0
                    while chunk := proc.stdout.read(1024**2):
                        h.update(chunk)
                        total += len(chunk)
                    if (
                        proc.wait()
                        or total != size
                        or (digest and h.hexdigest() != digest)
                    ):
                        raise RuntimeError("restore drill failed")
    print(
        f"Verified restored SQLite and {int(bool(entries))} of {len(entries)} objects"
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--drill", action="store_true")
    parser.add_argument("--recover", nargs=2, metavar=("SNAPSHOT", "NEW_DIRECTORY"))
    args = parser.parse_args()
    if args.recover:
        snap, dest = args.recover
        with tempfile.TemporaryDirectory(dir=Path(dest).parent) as tmp:
            run("restore", snap, "--target", tmp, "--verify")
            root = Path(tmp) / "data"
            root.mkdir(exist_ok=True)
            (Path(tmp) / "tmp/hub.db").rename(root / "hub.db")
            backup.restore(root / "hub.db", Path(dest))
    elif args.drill:
        drill(Path("/tmp"), Path("/data"))
    else:
        publish(Path("/data"), Path("/tmp"))
