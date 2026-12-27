"""Keep the offline Kiwix library current without ever serving a bad file.

fetch: for each book in books.json, find the newest release in the Kiwix
OPDS catalog, download it into staging (resumable, rate limited), check its
size, SHA-256 and ZIM header, and rename it into zim/ beside the release it
replaces. A download that fails its SHA-256 has only the pieces whose
metalink SHA-1 differs fetched again; mirrors behind the download redirector
can serve a short or damaged copy, and a 100 GB book is not worth refetching
for that. Writes the files the library should list (newest release of each
book) and the books that failed. A failed book keeps its served release.
Then, when the installed world map is older than maps.json allows, the
newest Protomaps planet build is downloaded the same way (size, MD5 from the
build list, PMTiles header) and planet.pmtiles is pointed at it; the map
viewer's scripts, fonts and sprites are installed from pinned SHA-256s.

finish: wait until kiwix-serve lists exactly the library's books, load each
book's main page and, where it has a full-text index, run a search (a
replica that has not reloaded the library yet gets until the timeout). Only
then move superseded releases to previous/ (one kept per book). The map
server must serve the viewer, its assets and the planet header before older
planet files are deleted. Fails when verification or any fetch failed.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

CATALOG = "https://opds.library.kiwix.org/catalog/v2/entries"
ATOM = "{http://www.w3.org/2005/Atom}"
METALINK = "{urn:ietf:params:xml:ns:metalink}"
ZIM_MAGIC = 0x044D495A
# The catalog has linked both the archive and its metalink; accept either.
RELEASE = re.compile(r"/(?P<stem>[^/]+)_(?P<date>\d{4}-\d{2})\.zim(?:\.meta4)?$")
CHUNK = 1 << 20
FLUSH_EVERY = 64 << 20
RETRY_DELAY = 60
USER_AGENT = "homelab-offline-library/1 (+https://kiwix.org)"
LIBRARY_FILES = "library-files.txt"
FAILED = "fetch-failed.json"
MAP_BUILDS = "https://build-metadata.protomaps.dev/builds.json"
MAP_DOWNLOADS = "https://build.protomaps.com"
MAP_BUILD = re.compile(r"(?P<date>\d{8})\.pmtiles")
MAP_FILE = re.compile(r"planet_(?P<date>\d{8})\.pmtiles")
MAP_LINK = "planet.pmtiles"
PMTILES_MAGIC = b"PMTiles\x03"


class UpdateError(Exception):
    pass


@dataclass(frozen=True)
class Book:
    name: str
    flavour: str = ""

    @property
    def stem(self) -> str:
        return f"{self.name}_{self.flavour}" if self.flavour else self.name


@dataclass(frozen=True)
class Release:
    stem: str
    date: str
    url: str

    @property
    def filename(self) -> str:
        return f"{self.stem}_{self.date}.zim"

    @property
    def meta4(self) -> str:
        return f"{self.url}.meta4"


@dataclass(frozen=True)
class Metalink:
    size: int
    sha256: str
    piece_length: int = 0
    pieces: tuple[str, ...] = ()

    def piece(self, index: int) -> tuple[int, int]:
        """Offset and length of one piece."""
        offset = index * self.piece_length
        return offset, min(self.piece_length, self.size - offset)


class Damaged(UpdateError):
    """The file's SHA-256 is wrong; `pieces` lists the pieces that differ."""

    def __init__(self, message: str, pieces: list[int]) -> None:
        super().__init__(message)
        self.pieces = pieces


@dataclass(frozen=True)
class MapBuild:
    date: str
    size: int
    md5: str

    @property
    def filename(self) -> str:
        return f"planet_{self.date}.pmtiles"

    @property
    def url(self) -> str:
        return f"{MAP_DOWNLOADS}/{self.date}.pmtiles"


def load_books(path: Path) -> list[Book]:
    books = [Book(**entry) for entry in json.loads(path.read_text())["books"]]
    stems = [book.stem for book in books]
    if len(stems) != len(set(stems)):
        raise UpdateError("books.json lists a book twice")
    return books


def http_get(
    url: str, timeout: float = 60, headers: dict[str, str] | None = None
) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, **(headers or {})}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def latest_release(book: Book, feed: bytes) -> Release:
    """The newest release of exactly this name and flavour in an OPDS feed."""
    releases = []
    for link in ET.fromstring(feed).iter(f"{ATOM}link"):
        if "acquisition" not in link.get("rel", ""):
            continue
        match = RELEASE.search(link.get("href", ""))
        if match and match["stem"] == book.stem:
            releases.append(
                Release(
                    book.stem, match["date"], link.attrib["href"].removesuffix(".meta4")
                )
            )
    if not releases:
        raise UpdateError(f"{book.stem}: not in the Kiwix catalog")
    return max(releases, key=lambda release: release.date)


def parse_metalink(document: bytes, filename: str) -> Metalink:
    for entry in ET.fromstring(document).iter(f"{METALINK}file"):
        if entry.get("name") != filename:
            continue
        size = entry.findtext(f"{METALINK}size")
        digest = next(
            (
                (hash_.text or "").strip().lower()
                for hash_ in entry.findall(f"{METALINK}hash")
                if hash_.get("type") == "sha-256"
            ),
            "",
        )
        if size is None or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise UpdateError(f"{filename}: metalink has no size or SHA-256")
        pieces = entry.find(f"{METALINK}pieces")
        if pieces is None or pieces.get("type") != "sha-1":
            return Metalink(int(size), digest)
        hashes = tuple(
            (hash_.text or "").strip().lower()
            for hash_ in pieces.iter(f"{METALINK}hash")
        )
        length = int(pieces.get("length", "0"))
        if length <= 0 or len(hashes) != -(-int(size) // length):
            return Metalink(int(size), digest)
        return Metalink(int(size), digest, length, hashes)
    raise UpdateError(f"{filename}: metalink does not describe this file")


def releases_of(directory: Path, stem: str, suffix: str = ".zim") -> list[Path]:
    """Files in `directory` holding releases of exactly this book, oldest first."""
    pattern = re.compile(rf"{re.escape(stem)}_\d{{4}}-\d{{2}}{re.escape(suffix)}")
    return sorted(path for path in directory.iterdir() if pattern.fullmatch(path.name))


def check_space(directory: Path, needed: int, reserve: int) -> None:
    free = shutil.disk_usage(directory).free
    if free - needed < reserve:
        raise UpdateError(
            f"needs {needed / 1e9:.1f} GB with {reserve / 1e9:.0f} GB spare, "
            f"{free / 1e9:.1f} GB free"
        )


def drop_cache(handle: BinaryIO) -> None:
    """Write back and evict a file's cached pages.

    Page cache counts against the container's memory limit, and NFS writes
    it back slower than a download fills it: without this, multi-GB files
    got the fetch step OOM-killed.
    """
    handle.flush()
    os.fsync(handle.fileno())
    os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def download(url: str, part: Path, size: int, rate: int, attempts: int = 5) -> None:
    """Resume `part` up to `size` bytes, sleeping to stay under `rate` B/s.

    A mirror that stops short or stalls past the read timeout is retried
    from where it stopped; the last attempt's error fails the book.
    """
    for attempt in range(1, attempts + 1):
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            part.unlink()
            offset = 0
        if offset == size:
            return
        try:
            resume(url, part, offset, rate)
        except OSError as error:
            if attempt == attempts:
                raise
            print(f"{part.name}: {error}; resuming", flush=True)
            time.sleep(RETRY_DELAY)
    if part.stat().st_size != size:
        raise UpdateError(f"{url}: got {part.stat().st_size} of {size} bytes")


def resume(url: str, part: Path, offset: int, rate: int) -> None:
    """Append what the server sends from `offset`; it may stop short."""
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Range": f"bytes={offset}-"}
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        if offset and response.status != 206:
            raise UpdateError(f"{url}: server ignored the resume range")
        started = time.monotonic()
        copied = 0
        with part.open("ab") as output:
            while chunk := response.read(CHUNK):
                output.write(chunk)
                copied += len(chunk)
                if copied % FLUSH_EVERY < CHUNK:
                    drop_cache(output)
                ahead = copied / rate - (time.monotonic() - started)
                if ahead > 0:
                    time.sleep(ahead)
            drop_cache(output)


def fetch_range(url: str, part: Path, offset: int, length: int) -> None:
    """Overwrite `length` bytes of `part` at `offset` with the server's copy."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Range": f"bytes={offset}-{offset + length - 1}",
        },
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        if response.status != 206:
            raise UpdateError(f"{url}: server ignored the range")
        data = response.read(length + 1)
    if len(data) != length:
        raise UpdateError(f"{url}: got {len(data)} of {length} bytes at {offset}")
    with part.open("r+b") as output:
        output.seek(offset)
        output.write(data)
        drop_cache(output)


def verify_file(path: Path, expected: Metalink) -> None:
    if path.stat().st_size != expected.size:
        raise UpdateError(f"{path.name}: size {path.stat().st_size} != {expected.size}")
    with path.open("rb") as handle:
        if int.from_bytes(handle.read(4), "little") != ZIM_MAGIC:
            raise UpdateError(f"{path.name}: not a ZIM file")
        handle.seek(0)
        digest = hashlib.sha256()
        damaged = []
        read = 0
        # Read piece by piece when the metalink has pieces, so each read is
        # also checked against its piece's SHA-1.
        while chunk := handle.read(expected.piece_length or CHUNK):
            digest.update(chunk)
            if expected.pieces:
                index = read // expected.piece_length
                if hashlib.sha1(chunk).hexdigest() != expected.pieces[index]:
                    damaged.append(index)
            read += len(chunk)
            if read % FLUSH_EVERY < len(chunk):
                drop_cache(handle)
    if digest.hexdigest() != expected.sha256:
        raise Damaged(f"{path.name}: SHA-256 mismatch", damaged)


def verify_or_repair(
    url: str,
    part: Path,
    expected: Metalink,
    repair: Callable[[str, Path, int, int], None],
    rounds: int = 3,
) -> None:
    """Verify `part`, refetching damaged pieces up to `rounds` times."""
    for _ in range(rounds):
        try:
            verify_file(part, expected)
            return
        except Damaged as error:
            if not error.pieces:
                raise
            print(
                f"{part.name}: refetching {len(error.pieces)} damaged pieces",
                flush=True,
            )
            for index in error.pieces:
                repair(url, part, *expected.piece(index))
    verify_file(part, expected)


def update_book(
    root: Path,
    book: Book,
    *,
    fetch: Callable[[str], bytes],
    transfer: Callable[[str, Path, int], None],
    repair: Callable[[str, Path, int, int], None],
    reserve: int,
) -> str:
    query = urllib.parse.urlencode({"name": book.name, "count": 100})
    release = latest_release(book, fetch(f"{CATALOG}?{query}"))
    current = releases_of(root / "zim", book.stem)
    if current and current[-1].name >= release.filename:
        return f"{book.stem}: current ({current[-1].name})"
    expected = parse_metalink(fetch(release.meta4), release.filename)
    part = root / "staging" / f"{release.filename}.part"
    # A partial download of a release the catalog has since replaced only
    # takes space.
    for stale in releases_of(root / "staging", book.stem, ".zim.part"):
        if stale != part:
            stale.unlink()
    done = part.stat().st_size if part.exists() else 0
    check_space(root, max(expected.size - done, 0), reserve)
    transfer(release.url, part, expected.size)
    try:
        verify_or_repair(release.url, part, expected, repair)
    except UpdateError:
        part.unlink()
        raise
    os.replace(part, root / "zim" / release.filename)
    return f"{book.stem}: installed {release.filename}"


def library_files(root: Path, books: list[Book]) -> list[Path]:
    """The newest release of each book plus any ZIM no book claims."""
    claimed: set[Path] = set()
    newest = []
    for book in books:
        releases = releases_of(root / "zim", book.stem)
        claimed.update(releases)
        newest.extend(releases[-1:])
    unclaimed = sorted(set((root / "zim").glob("*.zim")) - claimed)
    return sorted(newest) + unclaimed


def latest_map(builds: bytes) -> MapBuild:
    """The newest planet build that has a size and an MD5 to check."""
    candidates = []
    for build in json.loads(builds):
        match = MAP_BUILD.fullmatch(str(build.get("key", "")))
        if match and build.get("md5sum") and build.get("size"):
            md5 = base64.b64decode(build["md5sum"]).hex()
            candidates.append(MapBuild(match["date"], int(build["size"]), md5))
    if not candidates:
        raise UpdateError("no Protomaps planet build lists an MD5")
    return max(candidates, key=lambda build: build.date)


def map_files(root: Path) -> list[Path]:
    """Installed planet files, oldest first."""
    return sorted(path for path in root.iterdir() if MAP_FILE.fullmatch(path.name))


def map_date(path: Path) -> datetime.date:
    match = MAP_FILE.fullmatch(path.name)
    if match is None:
        raise UpdateError(f"{path.name}: not a planet file")
    return datetime.datetime.strptime(match["date"], "%Y%m%d").date()


def link_map(root: Path, target: Path) -> None:
    """Point planet.pmtiles at `target` in one rename."""
    link = root / MAP_LINK
    if link.is_symlink() and os.readlink(link) == target.name:
        return
    temporary = root / f".{MAP_LINK}.tmp"
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target.name)
    os.replace(temporary, link)


def md5_stream(handle: BinaryIO) -> str:
    """MD5 of the rest of a file, dropping it from the page cache as it goes."""
    digest = hashlib.md5(usedforsecurity=False)
    read = 0
    while chunk := handle.read(CHUNK):
        digest.update(chunk)
        read += len(chunk)
        if read % FLUSH_EVERY < len(chunk):
            drop_cache(handle)
    return digest.hexdigest()


def verify_map(path: Path, build: MapBuild) -> None:
    if path.stat().st_size != build.size:
        raise UpdateError(f"{path.name}: size {path.stat().st_size} != {build.size}")
    with path.open("rb") as handle:
        if handle.read(len(PMTILES_MAGIC)) != PMTILES_MAGIC:
            raise UpdateError(f"{path.name}: not a PMTiles v3 file")
        handle.seek(0)
        digest = md5_stream(handle)
    if digest != build.md5:
        raise UpdateError(f"{path.name}: MD5 mismatch")


def update_map(
    root: Path,
    *,
    fetch: Callable[[str], bytes],
    transfer: Callable[[str, Path, int], None],
    reserve: int,
    max_age_days: int,
    today: datetime.date,
) -> str:
    """Install the newest planet build once the served one is too old."""
    installed = map_files(root)
    if installed:
        link_map(root, installed[-1])
        if (today - map_date(installed[-1])).days < max_age_days:
            return f"maps: current ({installed[-1].name})"
    build = latest_map(fetch(MAP_BUILDS))
    if installed and installed[-1].name >= build.filename:
        return f"maps: current ({installed[-1].name}, newest build)"
    staging = root / "staging"
    staging.mkdir(exist_ok=True)
    part = staging / f"{build.filename}.part"
    for stale in staging.glob("planet_*.pmtiles.part"):
        if stale != part:
            stale.unlink()
    done = part.stat().st_size if part.exists() else 0
    check_space(root, max(build.size - done, 0), reserve)
    transfer(build.url, part, build.size)
    try:
        verify_map(part, build)
    except UpdateError:
        part.unlink()
        raise
    os.replace(part, root / build.filename)
    link_map(root, root / build.filename)
    return f"maps: installed {build.filename}"


def install_assets(
    root: Path, assets: list[dict[str, str]], fetch: Callable[[str], bytes]
) -> str:
    """Install the viewer's pinned files into assets/ unless already there.

    An asset with `unpack` is a tarball: members under those top-level paths
    (after the archive's own top directory) are extracted.
    """
    stamp = hashlib.sha256(json.dumps(assets, sort_keys=True).encode()).hexdigest()
    target = root / "assets"
    marker = target / ".manifest"
    if marker.exists() and marker.read_text() == stamp:
        return "map assets: current"
    build = root / "assets.next"
    shutil.rmtree(build, ignore_errors=True)
    build.mkdir()
    for asset in assets:
        data = fetch(asset["url"])
        if hashlib.sha256(data).hexdigest() != asset["sha256"]:
            raise UpdateError(f"{asset['url']}: SHA-256 mismatch")
        if "unpack" in asset:
            prefixes = tuple(asset["unpack"])
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                for member in archive.getmembers():
                    name = member.name.split("/", 1)[-1]
                    if "/" in member.name and name.startswith(prefixes):
                        member.name = name
                        archive.extract(member, build, filter="data")
        else:
            (build / asset["path"]).write_bytes(data)
    (build / ".manifest").write_text(stamp)
    old = root / "assets.old"
    shutil.rmtree(old, ignore_errors=True)
    if target.exists():
        os.replace(target, old)
    os.replace(build, target)
    shutil.rmtree(old, ignore_errors=True)
    return "map assets: installed"


def fetch_maps(args: argparse.Namespace) -> list[str]:
    """Update the map and its viewer; the names of the parts that failed."""
    manifest = json.loads(args.maps.read_text())
    failed = []
    steps: list[tuple[str, Callable[[], str]]] = [
        (
            "maps",
            lambda: update_map(
                args.maps_root,
                fetch=http_get,
                transfer=lambda url, part, size: download(url, part, size, args.rate),
                reserve=args.reserve,
                max_age_days=manifest["max_age_days"],
                today=datetime.date.today(),
            ),
        ),
        (
            "map assets",
            lambda: install_assets(args.maps_root, manifest["assets"], http_get),
        ),
    ]
    for name, step in steps:
        try:
            print(step(), flush=True)
        except (UpdateError, OSError, ValueError, tarfile.TarError) as error:
            failed.append(name)
            print(f"{name}: FAILED: {error}", file=sys.stderr, flush=True)
    return failed


def fetch_all(args: argparse.Namespace) -> int:
    root: Path = args.root
    for directory in ("zim", "previous", "staging"):
        (root / directory).mkdir(exist_ok=True)
    books = load_books(args.books)
    failed = []
    for book in books:
        try:
            result = update_book(
                root,
                book,
                fetch=http_get,
                transfer=lambda url, part, size: download(url, part, size, args.rate),
                repair=fetch_range,
                reserve=args.reserve,
            )
            print(result, flush=True)
        except (UpdateError, OSError, ET.ParseError) as error:
            failed.append(book.stem)
            print(f"{book.stem}: FAILED: {error}", file=sys.stderr, flush=True)
    files = library_files(root, books)
    claimed = {path for book in books for path in releases_of(root / "zim", book.stem)}
    for path in files:
        if path not in claimed:
            print(f"{path.name}: not in books.json; still served", flush=True)
    write_atomic(root / LIBRARY_FILES, "".join(f"zim/{p.name}\n" for p in files))
    failed += fetch_maps(args)
    write_atomic(root / FAILED, json.dumps(failed) + "\n")
    return 0


def write_atomic(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text)
    os.replace(temporary, path)


def catalog_books(feed: bytes) -> list[tuple[str, str, bool]]:
    """(book id, content path, searchable) for each served book.

    kiwix-serve refuses to search a book in several languages ("confusion of
    tongues", HTTP 400), so only single-language books with a full-text
    index count as searchable.
    """
    books = []
    for entry in ET.fromstring(feed).iter(f"{ATOM}entry"):
        book_id = (entry.findtext(f"{ATOM}id") or "").removeprefix("urn:uuid:")
        content = next(
            (
                link.get("href", "")
                for link in entry.iter(f"{ATOM}link")
                if link.get("type") == "text/html"
            ),
            "",
        )
        indexed = "_ftindex:yes" in (entry.findtext(f"{ATOM}tags") or "").split(";")
        one_language = "," not in (entry.findtext(f"{ATOM}language") or "")
        books.append((book_id, content, indexed and one_language))
    return books


def library_ids(library: Path) -> set[str]:
    return {book.attrib["id"] for book in ET.parse(library).getroot().iter("book")}


def verify_server(root: Path, url: str, timeout: float) -> list[str]:
    """Problems with the live server; empty when it serves the library."""
    wanted = library_ids(root / "library.xml")
    deadline = time.monotonic() + timeout
    while True:
        served = catalog_books(http_get(f"{url}/catalog/v2/entries?count=-1"))
        if {book_id for book_id, _, _ in served} == wanted:
            break
        if time.monotonic() > deadline:
            return [f"server lists {len(served)} books, library has {len(wanted)}"]
        time.sleep(10)
    checks = []
    for book_id, content, indexed in served:
        checks.append(f"{url}{content}")
        if indexed:
            checks.append(f"{url}/search?books.id={book_id}&pattern=the")
    # The catalog answer came from one replica; another may still be loading
    # the new library, so failed checks are retried until the deadline.
    while True:
        problems = []
        for check in checks:
            try:
                http_get(check, timeout=120)
            except OSError as error:
                problems.append((check, error))
        if not problems or time.monotonic() > deadline:
            break
        checks = [check for check, _ in problems]
        time.sleep(10)
    print(f"verified {len(served)} books, {len(problems)} problems", flush=True)
    return [f"{check}: {error}" for check, error in problems]


def verify_maps(url: str, host: str) -> list[str]:
    """Problems with the map server; empty when it serves viewer and map."""
    headers = {"Host": host}
    checks: list[tuple[str, dict[str, str], Callable[[bytes], bool]]] = [
        ("/", headers, lambda body: b"/planet.pmtiles" in body),
        ("/assets/maplibre-gl.js", headers, lambda body: len(body) > 0),
        (
            "/assets/fonts/Noto%20Sans%20Regular/0-255.pbf",
            headers,
            lambda body: len(body) > 0,
        ),
        (
            f"/{MAP_LINK}",
            {**headers, "Range": f"bytes=0-{len(PMTILES_MAGIC) - 1}"},
            lambda body: body == PMTILES_MAGIC,
        ),
    ]
    problems = []
    for path, request_headers, valid in checks:
        try:
            if not valid(http_get(f"{url}{path}", headers=request_headers)):
                problems.append(f"{url}{path} (Host {host}): unexpected content")
        except OSError as error:
            problems.append(f"{url}{path} (Host {host}): {error}")
    print(f"verified map server, {len(problems)} problems", flush=True)
    return problems


def prune_maps(root: Path) -> list[str]:
    """Delete planet files planet.pmtiles no longer points at."""
    served = os.readlink(root / MAP_LINK)
    removed = []
    for old in map_files(root):
        if old.name != served:
            old.unlink()
            removed.append(f"{old.name} deleted")
    return removed


def rotate(root: Path, books: list[Book]) -> list[str]:
    """Move superseded releases to previous/, keeping one per book."""
    moved = []
    for book in books:
        for old in releases_of(root / "zim", book.stem)[:-1]:
            os.replace(old, root / "previous" / old.name)
            moved.append(f"{old.name} -> previous/")
        for old in releases_of(root / "previous", book.stem)[:-1]:
            old.unlink()
            moved.append(f"{old.name} deleted")
    return moved


def finish(args: argparse.Namespace) -> int:
    root: Path = args.root
    problems = verify_server(root, args.url, args.timeout)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print("superseded releases left in zim/ for rollback", file=sys.stderr)
    else:
        for line in rotate(root, load_books(args.books)):
            print(line, flush=True)
    map_problems = verify_maps(args.maps_url, args.maps_host)
    for problem in map_problems:
        print(problem, file=sys.stderr)
    if map_problems:
        print("older planet files kept", file=sys.stderr)
    elif (args.maps_root / MAP_LINK).is_symlink():
        for line in prune_maps(args.maps_root):
            print(line, flush=True)
    problems += map_problems
    failed = json.loads((root / FAILED).read_text())
    if failed:
        print(f"fetch failed for: {', '.join(failed)}", file=sys.stderr)
    return 1 if problems or failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch")
    fetch.add_argument("--root", type=Path, required=True)
    fetch.add_argument("--books", type=Path, required=True)
    fetch.add_argument("--rate", type=int, default=20 << 20, help="bytes per second")
    fetch.add_argument("--reserve", type=int, default=100 << 30, help="bytes kept free")
    fetch.add_argument("--maps", type=Path, required=True, help="maps.json")
    fetch.add_argument("--maps-root", type=Path, required=True)
    done = commands.add_parser("finish")
    done.add_argument("--root", type=Path, required=True)
    done.add_argument("--books", type=Path, required=True)
    done.add_argument("--url", required=True)
    done.add_argument("--maps-root", type=Path, required=True)
    done.add_argument("--maps-url", required=True)
    done.add_argument("--maps-host", default="maps.homelab")
    done.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args(argv)
    return fetch_all(args) if args.command == "fetch" else finish(args)


if __name__ == "__main__":
    raise SystemExit(main())
