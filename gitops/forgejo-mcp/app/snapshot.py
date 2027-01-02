"""Search and list a repository from an in-memory copy of one commit.

Forgejo has no code search API, so the gateway downloads the commit's archive
once, keeps its text files in memory and answers from there.
"""

import fnmatch
import re
import tarfile
import threading
import zlib
from collections import OrderedDict
from collections.abc import Callable
from typing import IO

FILE_BYTES = 1 << 20
TOTAL_BYTES = 160 << 20
KEEP = 2
LINE = 240


class Snapshot:
    def __init__(self) -> None:
        self.paths: list[str] = []
        self.text: dict[str, bytes] = {}


def load(stream: IO[bytes], allowed: Callable[[str], bool]) -> Snapshot:
    """Read a tar.gz stream. Nothing is written to disk and links are skipped."""
    snapshot, total = Snapshot(), 0
    try:
        with tarfile.open(fileobj=stream, mode="r|gz") as tar:
            for member in tar:
                name = member.name.partition("/")[2]
                if not member.isfile() or not allowed(name):
                    continue
                snapshot.paths.append(name)
                if member.size > FILE_BYTES:
                    continue
                handle = tar.extractfile(member)
                data = handle.read() if handle else b""
                if b"\0" in data[:8192]:
                    continue
                total += len(data)
                if total > TOTAL_BYTES:
                    raise OSError("repository is too large to search")
                snapshot.text[name] = data
    except (tarfile.TarError, zlib.error, EOFError) as error:
        raise OSError("unreadable repository archive") from error
    snapshot.paths.sort()
    return snapshot


class Cache:
    """The last few commits. One download at a time keeps memory bounded."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.entries: OrderedDict[tuple[str, str], Snapshot] = OrderedDict()

    def get(self, repo: str, sha: str, fetch: Callable[[], Snapshot]) -> Snapshot:
        with self.lock:
            key = (repo, sha)
            if key not in self.entries:
                while len(self.entries) >= KEEP:
                    self.entries.popitem(last=False)
                self.entries[key] = fetch()
            self.entries.move_to_end(key)
            return self.entries[key]


def selected(name: str, path: str, glob: str) -> bool:
    if path and name != path and not name.startswith(path + "/"):
        return False
    return (
        not glob
        or fnmatch.fnmatchcase(name, glob)
        or fnmatch.fnmatchcase(name.rpartition("/")[2], glob)
    )


def page(kind: str, total: int, offset: int, rows: list[str]) -> str:
    end = offset + len(rows)
    more = f". More: offset={end}" if end < total else ""
    span = f"{offset + 1} to {end}" if rows else "none"
    return "\n".join([f"{kind}, showing {span}{more}", *rows])


def list_files(
    snapshot: Snapshot, path: str, glob: str, limit: int, offset: int = 0
) -> str:
    names = [n for n in snapshot.paths if selected(n, path, glob)]
    rows = names[offset : offset + limit]
    return page(f"{len(names)} files", len(names), offset, rows)


def excerpt(line: bytes, at: int) -> str:
    """Long lines are cut around the match, and say so."""
    start = max(0, at - LINE // 2) if len(line) > LINE else 0
    text = line[start : start + LINE].decode(errors="replace").strip()
    before = "[...] " if start else ""
    return before + text + (" [...]" if start + LINE < len(line) else "")


def search(
    snapshot: Snapshot, query: str, path: str, glob: str, limit: int, offset: int = 0
) -> str:
    """Literal, case-insensitive matches as path:line: text."""
    pattern = re.compile(re.escape(query.encode()), re.IGNORECASE)
    rows: list[str] = []
    matches = files = 0
    for name in snapshot.paths:
        data = snapshot.text.get(name)
        if data is None or not selected(name, path, glob) or not pattern.search(data):
            continue
        files += 1
        for number, line in enumerate(data.split(b"\n"), 1):
            found = pattern.search(line)
            if not found:
                continue
            if offset <= matches < offset + limit:
                rows.append(f"{name}:{number}: {excerpt(line, found.start())}")
            matches += 1
    kind = f"{matches} matching lines in {files} files"
    return page(kind, matches, offset, rows)


READ_BYTES = 200_000


def read_files(snapshot: Snapshot, paths: list[str]) -> str:
    """Several whole files. Those past the size budget are named, not cut."""
    parts, used = [], 0
    for path in paths:
        data = snapshot.text.get(path)
        if data is None:
            state = "binary or over 1 MiB" if path in snapshot.paths else "not found"
            parts.append(f"=== {path}: {state}")
        elif used + len(data) > READ_BYTES:
            parts.append(f"=== {path}: left out, read it with get_file_content")
        else:
            used += len(data)
            parts.append(f"=== {path}\n{data.decode(errors='replace')}")
    return "\n".join(parts)
