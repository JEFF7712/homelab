"""Compare identical snapshot and staged repository trees without modifying either."""

import mmap
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path


def measure(root: Path) -> float:
    start = time.monotonic()
    for name in ("homelab", "nixos-config"):
        subprocess.run(
            ["git", "-C", str(root / "jeff7712" / f"{name}.git"), "archive", "HEAD"],
            stdout=subprocess.DEVNULL,
            check=True,
        )
    return time.monotonic() - start


def sample_pack(path: Path) -> None:
    size = 128 * 1024
    blocks = path.stat().st_size // size
    fd = os.open(path, os.O_RDONLY | os.O_DIRECT)
    try:
        with mmap.mmap(-1, size) as buf:
            start = time.monotonic()
            for i in range(128):
                count = os.preadv(fd, [buf], (i * 7919 % blocks) * size)
                if count != size:
                    raise RuntimeError("short pack read")
            print(
                f"128 aligned 128 KiB reads in {time.monotonic() - start:.3f}s",
                flush=True,
            )
    finally:
        os.close(fd)


def main(source: Path, target: Path) -> None:
    if source.stat().st_dev == target.stat().st_dev:
        raise RuntimeError("Expected independent filesystems")
    for repo in sorted(target.glob("*/*.git")):
        subprocess.run(
            [
                "git",
                "-c",
                "core.commitGraph=false",
                "-C",
                str(repo),
                "fsck",
                "--full",
                "--no-dangling",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    print(f"Verified {len(list(target.glob('*/*.git')))} Git repositories", flush=True)
    pack = max(
        target.glob("*/*.git/objects/pack/*.pack"), key=lambda f: f.stat().st_size
    )
    for root in (source, target):
        if os.path.samefile(root, target):
            print("NVMe", flush=True)
        else:
            print("HDD", flush=True)
        sample_pack(root / pack.relative_to(target))
        samples = [measure(root) for _ in range(3)]
        print(
            f"Git archive seconds {samples}, median {statistics.median(samples):.3f}",
            flush=True,
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
