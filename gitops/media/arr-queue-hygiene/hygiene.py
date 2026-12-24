"""Purge stale unimportable queue items and redundant wanted albums from Lidarr (see header)."""

import datetime
import json
import os
import re
import shutil
import sys
import unicodedata
import urllib.error
import urllib.request
from typing import Any

TIMEOUT = 15
# Per-artist album/track listings of large catalogs take minutes, and a
# Lidarr catching up on scheduled work answers even the queue slowly.
CATALOG_TIMEOUT = 600
MONITOR_BATCH = 500
PAGE_SIZE = 200

LIDARR_HOST = os.environ.get("LIDARR_HOST", "lidarr.media")
IMPORT_PREFIX = "/config/extended/import/"
QUARANTINE_ROOT = "/lidarr-config/extended/import-quarantine"


class ApiError(Exception):
    pass


def api(
    method: str,
    base: str,
    api_key: str,
    path: str,
    body: dict | None = None,
    timeout: float = TIMEOUT,
) -> tuple[int, Any]:
    data = None
    headers = {"X-Api-Key": api_key, "Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return e.code, raw
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ApiError(f"{method} {base}{path}: {e}") from e


def parse_time(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.UTC)
    return parsed


def is_import_failed(record: dict) -> bool:
    state = (record.get("trackedDownloadState") or "").lower()
    if state in ("importfailed", "importblocked"):
        return True
    status = (record.get("status") or "").lower()
    sizeleft = record.get("sizeleft", 0)
    msgs = record.get("statusMessages") or []
    has_error_msgs = any(m.get("messages") for m in msgs) if msgs else False
    return (
        status == "completed"
        and sizeleft == 0
        and (bool(record.get("errorMessage")) or has_error_msgs)
    )


def record_time(
    record: dict,
    import_root: str = "/lidarr-config/extended/import",
) -> datetime.datetime | None:
    output = record.get("outputPath")
    if isinstance(output, str) and output.startswith(IMPORT_PREFIX):
        name = os.path.basename(output)
        path = os.path.join(import_root, name)
        if os.path.exists(path):
            try:
                mtime = os.path.getmtime(path)
                return datetime.datetime.fromtimestamp(mtime, tz=datetime.UTC)
            except OSError:
                pass
    dl_id = record.get("downloadId") or ""
    if dl_id.startswith("Arr-Extended_"):
        parts = dl_id.rsplit("_", 1)
        if len(parts) == 2 and parts[1].isdigit():
            try:
                ticks = int(parts[1])
                base = datetime.datetime(1, 1, 1, tzinfo=datetime.UTC)
                return base + datetime.timedelta(microseconds=ticks // 10)
            except (ValueError, OverflowError):
                pass
    return parse_time(record.get("estimatedCompletionTime"))


def is_stale(
    record: dict,
    now: datetime.datetime,
    retention_days: int,
    import_root: str = "/lidarr-config/extended/import",
) -> bool:
    completed = record_time(record, import_root=import_root)
    if completed is None:
        return False
    return (now - completed) >= datetime.timedelta(days=retention_days)


def select_stale(
    records: list,
    now: datetime.datetime,
    retention_days: int,
    import_root: str = "/lidarr-config/extended/import",
) -> list:
    return [
        r
        for r in records
        if is_import_failed(r)
        and is_stale(r, now, retention_days, import_root=import_root)
    ]


def fetch_queue(base: str, api_key: str) -> list:
    records: list = []
    page = 1
    while True:
        status, payload = api(
            "GET",
            base,
            api_key,
            f"/api/v1/queue?includeUnknownArtistItems=true&page={page}&pageSize={PAGE_SIZE}",
            timeout=CATALOG_TIMEOUT,
        )
        if status != 200 or not isinstance(payload, dict):
            raise ApiError(f"GET queue page {page} -> HTTP{status}")
        batch = payload.get("records", [])
        records.extend(batch)
        total = payload.get("totalRecords", len(records))
        if len(records) >= total or not batch:
            return records
        page += 1


def quarantine_dir(output_path: Any, stamp: str) -> str | None:
    if not isinstance(output_path, str):
        return None
    if not output_path.startswith(IMPORT_PREFIX):
        return None
    leaf = output_path[len(IMPORT_PREFIX) :].strip("/")
    if not leaf or "/" in leaf:
        return None
    return os.path.join(f"{QUARANTINE_ROOT}-{stamp}", leaf)


def move_to_quarantine(src: str, dest: str) -> str | None:
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if not os.path.isdir(src):
            return f"not a directory, skipped: {src}"
        shutil.move(src, dest)
        return None
    except OSError as e:
        return f"move failed {src}: {e}"


def notify(message: str) -> None:
    url = os.environ.get("NTFY_URL", "").rstrip("/")
    topic = os.environ.get("NTFY_TOPIC", "").strip("/")
    if not url or not topic:
        return
    req = urllib.request.Request(
        f"{url}/{topic}",
        data=message.encode(),
        headers={"Title": "lidarr queue hygiene"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT):
            pass
    except Exception as e:  # best effort: never fail the run on notify
        print(f"ntfy notification failed: {e}")


def required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ApiError(f"missing required env {name}")
    return value


def purge_queue(
    base: str,
    api_key: str,
    now: datetime.datetime,
    retention: int,
) -> list[str]:
    problems: list[str] = []
    records = fetch_queue(base, api_key)
    stale = select_stale(records, now, retention)
    print(f"queue: {len(records)} total, {len(stale)} stale importFailed")
    if not stale:
        print("OK: nothing to purge")
        return problems
    ids = [r["id"] for r in stale]
    stamp = now.strftime("%Y-%m-%d")
    moved, file_notes = 0, []
    for record in stale:
        dest = quarantine_dir(record.get("outputPath"), stamp)
        if dest is None:
            continue
        src = os.path.join(
            "/lidarr-config/extended/import",
            os.path.basename(dest),
        )
        note = move_to_quarantine(src, dest)
        if note is None:
            moved += 1
        else:
            file_notes.append(f"{record.get('title')}: {note}")
    chunk_size = 100
    for i in range(0, len(ids), chunk_size):
        batch_ids = ids[i : i + chunk_size]
        status, _ = api(
            "DELETE",
            base,
            api_key,
            "/api/v1/queue/bulk?removeFromClient=true&blocklist=false",
            {"ids": batch_ids},
        )
        if status not in (200, 202):
            problems.append(
                f"DELETE queue/bulk chunk {i // chunk_size} -> HTTP{status}"
            )
    if problems:
        return problems
    titles = [str(r.get("title", "?")) for r in stale]
    print(f"purged {len(ids)} queue items, quarantined {moved} dirs")
    for note in file_notes:
        print(f"  file: {note}")
    notify(
        f"lidarr hygiene purged {len(ids)} stale importFailed items "
        f"({moved} dirs quarantined): " + ", ".join(titles[:10])
    )
    return problems


def title_key(value: Any) -> str:
    text = unicodedata.normalize("NFKD", value if isinstance(value, str) else "")
    return re.sub(r"[^a-z0-9]", "", text.lower())


def redundant_albums(albums: list, tracks: list) -> list:
    """Monitored, fileless albums whose every recording is already on disk.

    MusicBrainz often lists a song as a single, a duplicate release group and
    an album track. Lidarr imports the download into the copy it already has
    (as an "upgrade"), so the other stays wanted forever and soularr re-grabs
    it hourly (Mustard "100 Bands", 18 loops by 2026-12-24). Any release
    matches by recording MBID; singles also match by normalized track title,
    since a single often carries its own recording of the album track. Full
    albums never match by title alone (live albums reuse studio titles).
    """
    owned = {
        t.get("foreignRecordingId")
        for t in tracks
        if t.get("hasFile") and t.get("foreignRecordingId")
    }
    owned_titles = {title_key(t.get("title")) for t in tracks if t.get("hasFile")} - {
        ""
    }
    by_album: dict[int, list] = {}
    for track in tracks:
        by_album.setdefault(track.get("albumId"), []).append(track)
    selected = []
    for album in albums:
        if not album.get("monitored"):
            continue
        if (album.get("statistics") or {}).get("trackFileCount", 0):
            continue
        album_tracks = by_album.get(album.get("id"), [])
        if not album_tracks:
            continue
        if all(t.get("foreignRecordingId") in owned for t in album_tracks) or (
            album.get("albumType") == "Single"
            and all(title_key(t.get("title")) in owned_titles for t in album_tracks)
        ):
            selected.append(album)
    return selected


def unmonitor_redundant(base: str, api_key: str) -> list[str]:
    problems: list[str] = []
    status, artists = api(
        "GET", base, api_key, "/api/v1/artist", timeout=CATALOG_TIMEOUT
    )
    if status != 200 or not isinstance(artists, list):
        return [f"GET artist -> HTTP{status}"]
    selected: list[tuple[str, dict]] = []
    for artist in artists:
        artist_id = artist.get("id")
        try:
            s1, albums = api(
                "GET",
                base,
                api_key,
                f"/api/v1/album?artistId={artist_id}",
                timeout=CATALOG_TIMEOUT,
            )
            s2, tracks = api(
                "GET",
                base,
                api_key,
                f"/api/v1/track?artistId={artist_id}",
                timeout=CATALOG_TIMEOUT,
            )
        except ApiError as e:
            problems.append(str(e))
            continue
        if (
            s1 != 200
            or s2 != 200
            or not isinstance(albums, list)
            or not isinstance(tracks, list)
        ):
            problems.append(f"catalog for artist {artist_id} -> HTTP{s1}/{s2}")
            continue
        for album in redundant_albums(albums, tracks):
            selected.append((str(artist.get("artistName")), album))
    # Each album/monitor call costs ~30 s in Lidarr whatever its size, so
    # send few large batches rather than one per artist.
    total = 0
    for i in range(0, len(selected), MONITOR_BATCH):
        batch = selected[i : i + MONITOR_BATCH]
        try:
            status, _ = api(
                "PUT",
                base,
                api_key,
                "/api/v1/album/monitor",
                {"albumIds": [a["id"] for _, a in batch], "monitored": False},
                timeout=CATALOG_TIMEOUT,
            )
        except ApiError as e:
            problems.append(str(e))
            continue
        if status not in (200, 202):
            problems.append(
                f"PUT album/monitor batch {i // MONITOR_BATCH} -> HTTP{status}"
            )
            continue
        total += len(batch)
        for name, album in batch:
            print(f"unmonitored: {name} - {album.get('title')}")
    print(f"unmonitored {total} albums already covered by owned recordings")
    return problems


def run() -> int:
    problems: list[str] = []
    try:
        api_key = required_env("LIDARR_API_KEY")
        retention = int(os.environ.get("RETENTION_DAYS", "3"))
        base = f"http://{LIDARR_HOST}"
        now = datetime.datetime.now(datetime.UTC)
        # Independent passes: a busy Lidarr failing one must not skip the other.
        for step in (
            lambda: purge_queue(base, api_key, now, retention),
            lambda: unmonitor_redundant(base, api_key),
        ):
            try:
                problems.extend(step())
            except ApiError as e:
                problems.append(str(e))
    except ApiError as e:
        problems.append(str(e))
    except ValueError as e:
        problems.append(f"bad RETENTION_DAYS: {e}")
    if problems:
        print("FAIL:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("OK: hygiene pass complete")
    return 0


if __name__ == "__main__":
    sys.exit(run())
