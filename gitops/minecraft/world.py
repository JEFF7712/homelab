"""World selection on the live volume and its NFS copy."""

import shutil
from pathlib import Path

# Change this to start a new world. The previous one is set aside, never deleted.
WORLD = "2026-12-22"


def renew(data: Path, backup: Path, world: str) -> None:
    """Set the previous world aside once, on both volumes."""
    markers = [data / ".world-id", backup / ".world-id"]
    # Either marker is enough: losing one volume must not discard the other's world.
    if not any(m.exists() and m.read_text() == world for m in markers):
        for volume in (data, backup):
            if (volume / "world").exists():
                (volume / "world").rename(volume / f"world-before-{world}")
        for name in (".pregen-started", ".pregen-done"):
            (data / name).unlink(missing_ok=True)
        shutil.rmtree(data / "config/chunky/tasks", ignore_errors=True)
    for marker in markers:
        marker.write_text(world)


def restore(source: Path, target: Path) -> None:
    """Seed an empty world volume from the NFS copy, keeping the copy intact."""
    if (target / "world/level.dat").exists() or not (source / "world").is_dir():
        return
    partial = target / "world.partial"
    shutil.rmtree(partial, ignore_errors=True)
    shutil.copytree(source / "world", partial)
    for path in source.glob("*.json"):
        shutil.copy2(path, target / path.name)
    partial.rename(target / "world")
