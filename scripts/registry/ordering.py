"""Refuse manifests that reference an upstream image the registry may not hold.

Zot fetches a missing upstream digest on first use, and `registry-lock-import`
prefetches every digest the lock on main names. A change that adds a lock entry
and points a workload at it together gets neither before Flux applies it: a
Recreate deployment stops its old pod and then waits for the fetch, or fails
when upstream is down (Home Assistant, 2026-10-27).

So every `registry.rupan.dev/upstream/...@sha256:...` in gitops at HEAD must be
in the lock at the merge base, or a commit in the change must state that the
image was fetched ahead of it:

    Registry-Prefetched: upstream/<registry>/<repository>@sha256:<digest>

`just registry-prefetch <reference>` fetches the image and prints that line.
The scheduled registry-advance does the same for the updates it opens.

A change may also bring at most MAX_IMAGES new upstream images: 26 in one merge
(2026-12-21) stalled every pull behind the registry's fetches, and the small
nodes ran out of disk and evicted pods. The images of one HelmRelease count
once, because its chart moves them together. A change that must bring more says
why in a commit message:

    Image-Batch: <reason>
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from typing import Any

REFERENCE = re.compile(
    r"registry\.rupan\.dev/(upstream/[A-Za-z0-9._/-]+?)(?::[A-Za-z0-9._-]+)?@(sha256:[0-9a-f]{64})"
)

TRAILER = "Registry-Prefetched"
MAX_IMAGES = 5
BATCH = re.compile(r"^Image-Batch: \S.*$", re.MULTILINE)
HELM_RELEASE = re.compile(r"^kind: HelmRelease\s*$", re.MULTILINE)
PREFETCHED = re.compile(
    rf"^{TRAILER}: (upstream/[A-Za-z0-9._/-]+)@(sha256:[0-9a-f]{{64}})\s*$",
    re.MULTILINE,
)


def imported(lock: Mapping[str, Any]) -> set[tuple[str, str]]:
    """(destination repository, digest) pairs the lock imports from upstream."""
    return {
        (entry["destination_repository"], entry["digest"])
        for entry in lock.get("images", [])
        if str(entry.get("destination_repository", "")).startswith("upstream/")
    }


def references(files: Iterable[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """Upstream mirror references by (repository, digest), with their locations."""
    found: dict[tuple[str, str], list[str]] = {}
    for path, text in files:
        for number, line in enumerate(text.splitlines(), 1):
            for match in REFERENCE.finditer(line):
                found.setdefault((match[1], match[2]), []).append(f"{path}:{number}")
    return found


def prefetched(messages: str) -> set[tuple[str, str]]:
    """(repository, digest) pairs the change's commit messages say were fetched."""
    return {(match[1], match[2]) for match in PREFETCHED.finditer(messages)}


def premature(
    base_lock: Mapping[str, Any],
    files: Iterable[tuple[str, str]],
    messages: str = "",
) -> dict[tuple[str, str], list[str]]:
    """References to upstream digests neither on main nor stated as fetched."""
    ready = imported(base_lock) | prefetched(messages)
    return {key: where for key, where in references(files).items() if key not in ready}


def arriving(base: set[tuple[str, str]], files: Iterable[tuple[str, str]]) -> set[str]:
    """Upstream images new since the base, one HelmRelease file counting once."""
    found = set()
    for path, text in files:
        new = references([(path, text)]).keys() - base
        if new and HELM_RELEASE.search(text):
            found.add(path)
        else:
            found |= {f"{repository}@{digest}" for repository, digest in new}
    return found


def base_references(root: pathlib.Path, base: str) -> set[tuple[str, str]]:
    """Every upstream reference in gitops at the base commit."""
    result = subprocess.run(
        ["git", "-C", str(root), "grep", "-h", "@sha256:", base, "--", "gitops"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode > 1:
        raise RuntimeError(result.stderr)
    return set(references([(base, result.stdout)]))


def gitops_files(root: pathlib.Path) -> Iterable[tuple[str, str]]:
    for path in sorted((root / "gitops").rglob("*")):
        if path.suffix in (".yaml", ".yml") and path.is_file():
            yield path.relative_to(root).as_posix(), path.read_text(errors="replace")


def base_lock(root: pathlib.Path, base: str) -> dict[str, Any] | None:
    result = subprocess.run(
        ["git", "-C", str(root), "show", f"{base}:registry/images.lock.json"],
        capture_output=True,
        text=True,
        check=False,
    )
    return json.loads(result.stdout) if result.returncode == 0 else None


def commit_messages(root: pathlib.Path, base: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "log", "--format=%B", f"{base}..HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="merge base commit")
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path.cwd())
    arguments = parser.parse_args(argv)
    lock = base_lock(arguments.root, arguments.base)
    if lock is None:
        print(f"import ordering: base {arguments.base} has no lock; skipped")
        return 0
    files = list(gitops_files(arguments.root))
    messages = commit_messages(arguments.root, arguments.base)
    new = arriving(base_references(arguments.root, arguments.base), files)
    if len(new) > MAX_IMAGES and not BATCH.search(messages):
        print("\n".join(sorted(new)), file=sys.stderr)
        print(
            f"This change brings {len(new)} new upstream images; at most "
            f"{MAX_IMAGES} may land together. Split it, or add an "
            "`Image-Batch: <reason>` line to a commit message.",
            file=sys.stderr,
        )
        return 1
    found = premature(lock, files, messages)
    if not found:
        print("import ordering: every upstream reference is on main or prefetched")
        return 0
    for (repository, digest), where in sorted(found.items()):
        print(
            f"{repository}@{digest} is not on main and not prefetched "
            f"(referenced at {', '.join(where)})",
            file=sys.stderr,
        )
    print(
        "Run `just registry-prefetch registry.rupan.dev/<repository>@<digest>` "
        f"and add the `{TRAILER}:` line it prints to a commit message.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
