"""Move the fixed December 12 batch between branches of nas-01's media union."""

import hashlib
import os
import shutil
import stat
import tempfile
from pathlib import Path

SOURCE = Path("/mnt/media-tank")
TARGET = Path("/mnt/media-3tb")
UNION = Path("/tank/media")
SNAPSHOT = SOURCE / ".zfs/snapshot/autosnap_2026-12-12_00:00:11_daily"
# Only these snapshot objects, identified by inode, byte count and mtime (ns).
BATCH = {
    132702: (92504722961, 1791539069210671480),
    115054: (89343946752, 1791356191972846147),
    132888: (88270718271, 1791534885670982083),
    132898: (78467610466, 1791543979395080469),
    85838: (75754629962, 1790327325022718589),
    132278: (72814480399, 1791542040518396394),
    136802: (47709419295, 1791725940467220192),
    150416: (47653568291, 1792366112054463827),
    150414: (45871750773, 1792410668347255079),
    150539: (45257684969, 1792330512717691016),
    166416: (44438308937, 1793308868720048368),
    150888: (44102974210, 1792418730998098173),
    150407: (43960440606, 1792344797118024053),
    150310: (43561212839, 1792356761787917752),
    150271: (43326662582, 1792391545248333012),
    151957: (43262428826, 1792405606882552700),
    164659: (42687476470, 1793282487278290067),
    150655: (40935441471, 1792370558106859194),
    150170: (40837603870, 1792312563732650219),
    151508: (28424223034, 1792427547842629877),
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
            raise RuntimeError("Insufficient free space on media3")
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
    if b"/mnt/media-3tb=RW" not in branches or b"/mnt/media-tank=RW" not in branches:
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
