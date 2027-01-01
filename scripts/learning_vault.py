"""Send the Obsidian vault to the learning server (docs/runbooks/learning.md).

Reads notes only and never writes to the vault. The server replaces its copy.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

FOLDERS = {
    "Notes": "concept",
    "Resources": "reading",
    "Projects": "project",
    "Blogs": "writing",
}
META = ("url", "source", "author", "publication", "publish", "rating", "description")
POD_COMMAND = [
    "kubectl",
    "-n",
    "ankibase",
    "exec",
    "-i",
    "deploy/ankibase",
    "-c",
    "learn",
    "--",
    "python",
    "/app/learn_server.py",
    "import-notes",
]


def strings(value: Any) -> list[str]:
    items = value if isinstance(value, list) else [value]
    return [str(item) for item in items if item not in (None, "")]


def links(text: str) -> list[str]:
    targets = re.findall(r"(?<!!)\[\[([^\]|#]+)", text)
    return sorted({target.rstrip("\\").strip() for target in targets})


def parse(path: Path, vault: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    meta: Any = {}
    body = text
    match = re.match(r"---\n(.*?)\n---[ \t]*(?:\n|$)", text, re.S)
    if match:
        body = text[match.end() :]
        try:
            meta = yaml.safe_load(match[1])
        except yaml.YAMLError:
            print(f"ignoring invalid frontmatter in {path.name}", file=sys.stderr)
    if not isinstance(meta, dict):
        meta = {}
    relative = path.relative_to(vault)
    return {
        "path": str(relative),
        "title": path.stem,
        "aliases": strings(meta.get("aliases")),
        "tags": strings(meta.get("tags")),
        "kind": "map" if "MOCs" in relative.parts else FOLDERS[relative.parts[0]],
        "status": str(meta["status"]) if meta.get("status") else None,
        "links": links(text),
        "meta": {key: strings(meta[key]) for key in META if strings(meta.get(key))},
        "body": body.strip(),
    }


def collect(vault: Path) -> list[dict[str, Any]]:
    return [
        parse(path, vault)
        for folder in FOLDERS
        for path in sorted((vault / folder).rglob("*.md"))
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--vault", type=Path, default=Path.home() / "obsidian/vaults/main"
    )
    parser.add_argument("--dry-run", action="store_true", help="count, send nothing")
    parser.add_argument("--force", action="store_true", help="allow a large removal")
    args = parser.parse_args()
    notes = collect(args.vault)
    if args.dry_run:
        kinds = [note["kind"] for note in notes]
        print({kind: kinds.count(kind) for kind in sorted(set(kinds))})
        return
    command = POD_COMMAND + (["--force"] if args.force else [])
    done = subprocess.run(command, input=json.dumps(notes), text=True, check=False)
    sys.exit(done.returncode)


if __name__ == "__main__":
    main()
