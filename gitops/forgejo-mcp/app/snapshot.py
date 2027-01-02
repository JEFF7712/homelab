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


def list_files(snapshot: Snapshot, path: str, glob: str, limit: int) -> str:
    names = [n for n in snapshot.paths if selected(n, path, glob)]
    shown = names[:limit]
    return "\n".join([f"{len(names)} files, showing {len(shown)}", *shown])


def search(snapshot: Snapshot, query: str, path: str, glob: str, limit: int) -> str:
    """Literal, case-insensitive matches as path:line: text."""
    pattern = re.compile(re.escape(query.encode()), re.IGNORECASE)
    shown: list[str] = []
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
            matches += 1
            if len(shown) < limit:
                start = max(0, found.start() - LINE // 2) if len(line) > LINE else 0
                text = line[start : start + LINE].decode(errors="replace").strip()
                shown.append(f"{name}:{number}: {text}")
    head = f"{matches} matching lines in {files} files, showing {len(shown)}"
    return "\n".join([head, *shown])
