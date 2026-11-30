"""Vendor a tagged canvas-mcp release into gitops/canvas (`just canvas-vendor`).

The application lives in JEFF7712/canvas-mcp (public, mirrored to GitHub).
The cluster runs it from ConfigMaps, so homelab carries an exact copy of a
tagged release: this clones the tag, runs its offline test suite, copies
app/*.py and vendor/* into gitops/canvas, and records the commit and every
file's SHA-256 in gitops/canvas/SOURCE.json. tests/test_canvas_vendor.py
fails if the copy drifts from that record, so changes go upstream first.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "gitops/canvas"
SOURCE_RECORD = TARGET / "SOURCE.json"
REPOSITORY = "JEFF7712/canvas-mcp"
TAG = re.compile(r"^v\d+\.\d+\.\d+$")
# Upstream directory -> homelab directory; everything else stays upstream.
LAYOUT = {"app": "app", "vendor": "vendor"}


# The public GitHub mirror needs no credentials (agents' Forgejo keys reach
# only homelab). Forgejo is authoritative and pushes every commit there; the
# recorded commit and file hashes, not the host, are what tests check.
DEFAULT_SOURCE = f"https://github.com/{REPOSITORY}.git"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def vendored_files(root: Path) -> list[dict[str, str]]:
    """[{path, sha256}] for every vendored file under root.

    A list of objects rather than a path -> hash map: secret scanners read
    '"canvas_access.py": "<64 hex>"' as an access key.
    """
    files = []
    for upstream, local in LAYOUT.items():
        for path in sorted((root / upstream).glob("*")):
            if path.is_file() and not path.name.startswith("."):
                files.append({"path": f"{local}/{path.name}", "sha256": sha256(path)})
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description="Vendor a tagged canvas-mcp release.")
    parser.add_argument("tag", help="release tag, e.g. v0.1.0")
    parser.add_argument("--source", help="git URL (default: the public GitHub mirror)")
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()
    if not TAG.match(args.tag):
        print("tag must look like v1.2.3", file=sys.stderr)
        return 2
    source = args.source or DEFAULT_SOURCE
    with tempfile.TemporaryDirectory() as temporary:
        checkout = Path(temporary) / "canvas-mcp"
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--depth",
                "1",
                "--branch",
                args.tag,
                source,
                str(checkout),
            ],
            check=True,
        )
        commit = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if not args.skip_tests:
            subprocess.run(
                [sys.executable, "-I", "-m", "unittest", "discover", "-s", "tests"],
                cwd=checkout,
                check=True,
            )
        for upstream, local in LAYOUT.items():
            destination = TARGET / local
            for old in destination.glob("*"):
                if old.is_file():
                    old.unlink()
            destination.mkdir(parents=True, exist_ok=True)
            for path in sorted((checkout / upstream).glob("*")):
                if path.is_file() and not path.name.startswith("."):
                    shutil.copy2(path, destination / path.name)
        record = {
            "repository": REPOSITORY,
            "tag": args.tag,
            "commit": commit,
            "files": vendored_files(checkout),
        }
    SOURCE_RECORD.write_text(json.dumps(record, indent=2) + "\n")
    print(
        f"Vendored {REPOSITORY} {args.tag} ({commit[:12]}): {len(record['files'])} files"
    )
    print(
        "Update the canvas-code/canvas-dependencies lists in gitops/canvas/kustomization.yaml if files changed."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
