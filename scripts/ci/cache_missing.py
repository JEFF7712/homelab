"""Name the cache targets that niks3 does not serve yet.

Reads nix-eval-jobs JSON lines and prints the attribute of every job with an
output the cache lacks. Building a target that is already published first copies
its closure into a fresh container: cache-publish rebuilt all 26 targets every
30 minutes and wrote about 27 GB each time, most of the wear that took
homelab-04's SSD past its rated life in December 2026.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable


def published(cache: str, path: str) -> bool:
    """Whether the cache serves a store path. Any doubt counts as missing."""
    name = path.removeprefix("/nix/store/").split("-", 1)[0]
    request = urllib.request.Request(f"{cache}/{name}.narinfo", method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError):
        return False


def missing(lines: Iterable[str], present: Callable[[str], bool]) -> list[str]:
    found = []
    for line in lines:
        if not line.strip():
            continue
        job = json.loads(line)
        outputs = [path for path in (job.get("outputs") or {}).values() if path]
        # An evaluation error stays selected, so the build reports it.
        if not outputs or not all(present(path) for path in outputs):
            found.append(job["attr"])
    return sorted(found)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True)
    args = parser.parse_args()
    for attr in missing(sys.stdin, lambda path: published(args.cache, path)):
        print(attr)


if __name__ == "__main__":
    main()
