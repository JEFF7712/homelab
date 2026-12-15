"""Publish disk usage of persistent host paths for the node exporter.

Runs as root from persist-usage-metrics.service and writes one Prometheus
textfile. Every path is walked once with ``du -x``, which stays on the path's
filesystem: overlay root filesystems of running containers and NFS volumes
under the kubelet directory are skipped instead of being counted twice.

In December 2026 homelab-04's btrfs allocated about 80 GiB more than its walks
summed. ``du -x`` cannot see three kinds of allocation, so they are published
separately:

- extents still allocated after in-place rewrites (``compsize`` on the
  ``--extents`` paths: disk usage above referenced bytes is that waste);
- files deleted while a process still holds them open;
- nested subvolumes, which ``du -x`` treats as another filesystem.
"""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

GIB = 1 << 30
OUTPUT_NAME = "persist-usage.prom"


@dataclass(frozen=True)
class Tree:
    path: str
    depth: int


def parse_tree(value: str) -> Tree:
    path, separator, depth = value.rpartition(":")
    if not separator:
        return Tree(value.rstrip("/") or "/", 0)
    if not depth.isdigit():
        raise argparse.ArgumentTypeError(f"depth must be a number: {value}")
    return Tree(path.rstrip("/") or "/", int(depth))


def parse_du(output: bytes) -> list[tuple[str, int]]:
    """Parse NUL-terminated ``du -B1 -0`` records into (path, bytes)."""
    rows = []
    for record in output.split(b"\0"):
        if not record:
            continue
        size, _, path = record.partition(b"\t")
        rows.append((path.decode("utf-8", "backslashreplace"), int(size)))
    return rows


def depth_below(path: str, root: str) -> int:
    if path == root:
        return 0
    relative = path[len(root) :].strip("/") if root != "/" else path.strip("/")
    return relative.count("/") + 1


def select(
    rows: list[tuple[str, int]], root: str, min_bytes: int
) -> list[tuple[str, int]]:
    """Keep the root, its direct children, and deeper entries of at least min_bytes.

    Bounds the series count: a deep walk names hundreds of small directories,
    while capacity questions are about the large ones.
    """
    return sorted(
        (path, size)
        for path, size in rows
        if depth_below(path, root) <= 1 or size >= min_bytes
    )


@dataclass(frozen=True)
class Extents:
    path: str
    disk: int
    referenced: int


def parse_compsize(output: str) -> tuple[int, int] | None:
    """(disk usage, referenced) bytes from the TOTAL row of ``compsize -b``."""
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[0] == "TOTAL":
            return int(fields[2]), int(fields[4])
    return None


def parse_subvolumes(output: str) -> list[str]:
    """Paths from ``btrfs subvolume list``, relative to the filesystem top level."""
    return sorted(
        line.split(" path ", 1)[1] for line in output.splitlines() if " path " in line
    )


def mount_sources(mountinfo: str) -> dict[str, str]:
    """Mount ID to mount source, from a /proc/<pid>/mountinfo body."""
    sources = {}
    for line in mountinfo.splitlines():
        fields = line.split()
        if " - " not in line or not fields:
            continue
        sources[fields[0]] = line.split(" - ", 1)[1].split()[1]
    return sources


def deleted_open_bytes(proc: Path, source: str) -> dict[str, int]:
    """Bytes of deleted regular files on source held open, keyed by process name.

    The mount source identifies the device across btrfs subvolumes and mount
    namespaces, where st_dev and paths both differ.
    """
    namespaces: dict[str, dict[str, str]] = {}
    seen: set[tuple[int, int]] = set()
    totals: dict[str, int] = {}
    for process in proc.iterdir():
        if not process.name.isdigit():
            continue
        try:
            namespace = os.readlink(process / "ns" / "mnt")
            if namespace not in namespaces:
                namespaces[namespace] = mount_sources(
                    (process / "mountinfo").read_text()
                )
            name = (process / "comm").read_text().strip()
            descriptors = list((process / "fd").iterdir())
        except OSError:
            continue
        for descriptor in descriptors:
            try:
                if not os.readlink(descriptor).endswith(" (deleted)"):
                    continue
                status = os.stat(descriptor)
                info = (process / "fdinfo" / descriptor.name).read_text()
            except OSError:
                continue
            mount = next(
                (
                    line.split()[1]
                    for line in info.splitlines()
                    if line.startswith("mnt_id:")
                ),
                None,
            )
            key = (status.st_dev, status.st_ino)
            if (
                not stat.S_ISREG(status.st_mode)
                or namespaces[namespace].get(mount or "") != source
                or key in seen
            ):
                continue
            seen.add(key)
            totals[name] = totals.get(name, 0) + status.st_blocks * 512
    return totals


def escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render(
    usage: list[tuple[str, int]],
    generations: int | None,
    failures: int,
    duration: float,
    now: float,
    extents: list[Extents] | None = None,
    deleted: dict[str, int] | None = None,
    subvolumes: list[str] | None = None,
) -> str:
    lines = [
        "# HELP homelab_path_disk_usage_bytes Bytes allocated under a host path (du -x).",
        "# TYPE homelab_path_disk_usage_bytes gauge",
        *(
            f'homelab_path_disk_usage_bytes{{path="{escape(path)}"}} {size}'
            for path, size in usage
        ),
    ]
    if generations is not None:
        lines += [
            "# HELP homelab_nix_system_generations NixOS system profile generations on disk.",
            "# TYPE homelab_nix_system_generations gauge",
            f"homelab_nix_system_generations {generations}",
        ]
    if extents:
        lines += [
            "# HELP homelab_path_extent_disk_bytes Bytes of btrfs extents allocated for a path (compsize).",
            "# TYPE homelab_path_extent_disk_bytes gauge",
            *(
                f'homelab_path_extent_disk_bytes{{path="{escape(e.path)}"}} {e.disk}'
                for e in extents
            ),
            "# HELP homelab_path_extent_referenced_bytes Bytes of those extents that files still reference.",
            "# TYPE homelab_path_extent_referenced_bytes gauge",
            *(
                f'homelab_path_extent_referenced_bytes{{path="{escape(e.path)}"}} {e.referenced}'
                for e in extents
            ),
        ]
    if deleted is not None:
        lines += [
            "# HELP homelab_deleted_open_bytes Bytes of deleted files still held open, by process.",
            "# TYPE homelab_deleted_open_bytes gauge",
            *(
                f'homelab_deleted_open_bytes{{process="{escape(name)}"}} {size}'
                for name, size in sorted(deleted.items())
            ),
        ]
    if subvolumes is not None:
        lines += [
            "# HELP homelab_btrfs_subvolumes Subvolumes on the walked btrfs filesystem.",
            "# TYPE homelab_btrfs_subvolumes gauge",
            f"homelab_btrfs_subvolumes {len(subvolumes)}",
            "# HELP homelab_btrfs_subvolume_info A subvolume path, relative to the top level (first 50).",
            "# TYPE homelab_btrfs_subvolume_info gauge",
            *(
                f'homelab_btrfs_subvolume_info{{subvolume="{escape(path)}"}} 1'
                for path in subvolumes[:50]
            ),
        ]
    lines += [
        "# HELP homelab_path_disk_usage_failures Walks in the last run that printed nothing usable.",
        "# TYPE homelab_path_disk_usage_failures gauge",
        f"homelab_path_disk_usage_failures {failures}",
        "# HELP homelab_path_disk_usage_duration_seconds Wall time of the last usage walk.",
        "# TYPE homelab_path_disk_usage_duration_seconds gauge",
        f"homelab_path_disk_usage_duration_seconds {duration:.3f}",
        "# HELP homelab_path_disk_usage_timestamp_seconds Completion time of the last usage walk.",
        "# TYPE homelab_path_disk_usage_timestamp_seconds gauge",
        f"homelab_path_disk_usage_timestamp_seconds {now:.0f}",
    ]
    return "\n".join(lines) + "\n"


def measure(tree: Tree, min_bytes: int) -> list[tuple[str, int]] | None:
    """Usage rows under tree, or None when the walk failed outright."""
    if not os.path.isdir(tree.path):
        return []
    result = subprocess.run(
        ["du", "-x", "-B1", "-0", "-d", str(tree.depth), tree.path],
        capture_output=True,
        check=False,
    )
    # Status 1 means some entries were unreadable or vanished mid-walk (CI
    # containers come and go); the totals printed are still the best figure.
    if result.returncode not in (0, 1) or not result.stdout:
        print(
            f"du {tree.path} failed ({result.returncode}): "
            + result.stderr.decode(errors="replace").strip()[-2000:],
            file=sys.stderr,
        )
        return None
    return select(parse_du(result.stdout), tree.path, min_bytes)


def measure_extents(path: str) -> Extents | None:
    if not os.path.exists(path):
        return None
    result = subprocess.run(
        ["compsize", "-x", "-b", path], capture_output=True, text=True, check=False
    )
    totals = parse_compsize(result.stdout) if result.returncode == 0 else None
    if totals is None:
        print(
            f"compsize {path} failed ({result.returncode}): {result.stderr.strip()[-2000:]}",
            file=sys.stderr,
        )
        return None
    return Extents(path, *totals)


def list_subvolumes(path: str) -> list[str] | None:
    result = subprocess.run(
        ["btrfs", "subvolume", "list", path],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(
            f"btrfs subvolume list {path} failed: {result.stderr.strip()[-2000:]}",
            file=sys.stderr,
        )
        return None
    return parse_subvolumes(result.stdout)


def source_of(mountinfo: str, mountpoint: str) -> str | None:
    for line in mountinfo.splitlines():
        fields = line.split()
        if " - " in line and len(fields) > 4 and fields[4] == mountpoint:
            return line.split(" - ", 1)[1].split()[1]
    return None


def count_generations(profiles: Path) -> int | None:
    if not profiles.is_dir():
        return None
    return sum(1 for _ in profiles.glob("system-*-link"))


def write_atomic(directory: Path, body: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".persist-usage.", dir=directory)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(body)
        os.chmod(temporary, 0o644)
        os.replace(temporary, directory / OUTPUT_NAME)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tree",
        type=parse_tree,
        action="append",
        required=True,
        help="PATH[:DEPTH] to walk; children deeper than one level need --min-bytes",
    )
    parser.add_argument("--min-bytes", type=int, default=GIB)
    parser.add_argument("--profiles", type=Path, default=Path("/nix/var/nix/profiles"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--extents",
        action="append",
        default=[],
        help="btrfs path whose allocated and referenced extent bytes to publish",
    )
    parser.add_argument(
        "--filesystem",
        help="btrfs mountpoint whose subvolumes and deleted open files to publish",
    )
    parser.add_argument("--proc", type=Path, default=Path("/proc"))
    args = parser.parse_args(argv)

    # A failed walk is reported, not raised: a failed unit on a NixOS host
    # makes the next switch-to-configuration exit 4 and blocks deployment.
    started = time.monotonic()
    usage: list[tuple[str, int]] = []
    failures = 0
    for tree in args.tree:
        rows = measure(tree, args.min_bytes)
        if rows is None:
            failures += 1
        else:
            usage += rows
    extents = []
    for path in args.extents:
        measured = measure_extents(path)
        if measured is None:
            failures += os.path.exists(path)
        else:
            extents.append(measured)
    deleted = subvolumes = None
    if args.filesystem:
        source = source_of(
            (args.proc / "self" / "mountinfo").read_text(), args.filesystem
        )
        if source is None:
            failures += 1
        else:
            deleted = deleted_open_bytes(args.proc, source)
            subvolumes = list_subvolumes(args.filesystem)
            failures += subvolumes is None
    body = render(
        usage,
        count_generations(args.profiles),
        failures,
        time.monotonic() - started,
        time.time(),
        extents,
        deleted,
        subvolumes,
    )
    write_atomic(args.output, body)


if __name__ == "__main__":
    main()
