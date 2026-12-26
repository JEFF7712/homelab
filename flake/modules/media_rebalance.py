"""Move the fixed December 25 batch between branches of nas-01's media union."""

import hashlib
import os
import shutil
import stat
import tempfile
from pathlib import Path

SOURCE = Path("/mnt/media-tank")
TARGET = Path("/mnt/media-2tb")
UNION = Path("/tank/media")
SNAPSHOT = SOURCE / ".zfs/snapshot/autosnap_2026-12-26_00:00:12_daily"
# Only these snapshot objects, identified by inode, byte count and mtime (ns).
BATCH = {
    165325: (40802035784, 1792735002252828760),
    150969: (40456705246, 1792411743874161151),
    151635: (40442927476, 1792465604540544425),
    166423: (38418566821, 1792710009150584115),
    149240: (36736305691, 1792317961484969678),
    165980: (36647347441, 1792775011579956247),
    167553: (35924473131, 1792741260924930686),
    142335: (34617767571, 1791953841247036065),
    136916: (32880752423, 1791760166277858613),
    143872: (32872326146, 1791950132650146452),
    165674: (32621297951, 1792664183849524464),
    151825: (32590082128, 1792413826986713721),
    151488: (32438839103, 1792618004739980869),
    151982: (32243058944, 1792438059784603937),
    166021: (32137324080, 1792662434213515917),
}


def check_file(path: Path, size: int, modified: int) -> os.stat_result:
    info = path.lstat()
    if (
        info.st_mode != stat.S_IFREG | 0o644
        or info.st_nlink != 1
        or (info.st_uid, info.st_gid) != (os.getuid(), os.getgid())
        or (info.st_size, info.st_mtime_ns) != (size, modified)
        or os.listxattr(path)
    ):
        raise RuntimeError(f"Unexpected attributes for inode {info.st_ino}")
    return info


def digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def relocate(source: Path, target: Path, snapshot: Path) -> None:
    original = snapshot.lstat()
    attrs = (original.st_size, original.st_mtime_ns)
    if not os.path.lexists(source):
        check_file(target, *attrs)
        if digest(snapshot) != digest(target):
            raise RuntimeError("Previously moved file differs from snapshot")
        return

    before = check_file(source, *attrs)
    if (before.st_ino, before.st_ctime_ns) != (
        original.st_ino,
        original.st_ctime_ns,
    ) or source.parent.is_symlink():
        raise RuntimeError("Snapshot identity changed")
    target.parent.mkdir(mode=0o755, exist_ok=True)
    if target.parent.is_symlink() or not target.parent.is_dir():
        raise RuntimeError("Invalid destination directory")
    if not os.path.lexists(target):
        if shutil.disk_usage(target.parent).free < original.st_size + 200 * 2**30:
            raise RuntimeError("Insufficient free space on the target disk")
        checksum = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".balance-") as tmp:
            with source.open("rb") as stream:
                while block := stream.read(4 * 1024 * 1024):
                    checksum.update(block)
                    tmp.write(block)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.utime(tmp.fileno(), ns=(before.st_atime_ns, before.st_mtime_ns))
            os.fsync(tmp.fileno())
            if checksum.digest() != digest(Path(tmp.name)):
                raise RuntimeError("Copy checksum mismatch")
            # Atomic publication without replacing an existing file.
            os.link(tmp.name, target)
    elif digest(source) != digest(target):
        raise RuntimeError("Destination conflict")

    check_file(target, *attrs)
    fd = os.open(target.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    after = check_file(source, *attrs)
    if (before.st_ino, before.st_ctime_ns) != (after.st_ino, after.st_ctime_ns):
        raise RuntimeError("Source changed during transfer")
    source.unlink()


def main() -> None:
    if not all(os.path.ismount(root) for root in (SOURCE, TARGET, UNION)):
        raise RuntimeError("Missing media mount")
    branches = os.getxattr(UNION / ".mergerfs", "user.mergerfs.branches").split(b":")
    if b"/mnt/media-2tb=NC" not in branches or b"/mnt/media-tank=RW" not in branches:
        raise RuntimeError("Unexpected mergerfs branches")
    files = {}
    for path in (SNAPSHOT / "movies").glob("*/*"):
        if path.parent.is_symlink():
            continue
        inode = path.lstat().st_ino
        if inode in BATCH:
            check_file(path, *BATCH[inode])
            files[inode] = path
    if files.keys() != BATCH.keys():
        raise RuntimeError("Incomplete snapshot inventory")
    for inode, path in files.items():
        relative = path.relative_to(SNAPSHOT)
        print(f"Starting inode {inode}", flush=True)
        relocate(SOURCE / relative, TARGET / relative, path)
        if (UNION / relative).stat().st_size != BATCH[inode][0]:
            raise RuntimeError("Unexpected size in media union")
        print(f"Verified inode {inode}, {BATCH[inode][0]} bytes", flush=True)


if __name__ == "__main__":
    main()
