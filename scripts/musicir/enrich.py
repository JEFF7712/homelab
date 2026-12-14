"""Gather public metadata for corpus songs: synced lyrics (LRCLIB), credits
and samples (MusicBrainz, Discogs), meaning and background (Genius,
Wikipedia) and tags (MusicBrainz, Discogs).

    python -m scripts.musicir.enrich OUT_DIR [--only TITLE]

Writes OUT_DIR/<slug>.enrichment.json per song. Responses are cached under
OUT_DIR/cache, so reruns are offline. Keep OUT_DIR outside Git: it holds
copyrighted lyrics and annotations. Tokens come from
~/.config/musicir/tokens.env (GENIUS_TOKEN, DISCOGS_TOKEN). Last.fm is left
out: its API answers "Pro Required" (error 33) for this key since 2026.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.musicir import sources

CORPUS = Path(__file__).with_name("corpus.json")
TOKENS = Path.home() / ".config/musicir/tokens.env"
# Identify the client without personal contact details.
USER_AGENT = "homelab-music-studio-research/0.1"
# Seconds between requests per host: MusicBrainz asks for one a second.
SPACING = {"musicbrainz.org": 1.1, "api.discogs.com": 1.1}
DEFAULT_SPACING = 0.3


class Fetcher:
    def __init__(self, cache: Path, secrets: dict[str, str]) -> None:
        self.cache = cache
        self.secrets = secrets
        self.last: dict[str, float] = {}
        self.refresh_covers = False
        cache.mkdir(parents=True, exist_ok=True)

    def get(
        self, url: str, params: dict[str, Any] | None = None, auth: str | None = None
    ) -> Any:
        """JSON from url (None on 404). auth names a secret: genius or discogs."""
        query = urllib.parse.urlencode(params or {})
        full = url + ("?" + query if query else "")
        key = hashlib.sha256(full.encode()).hexdigest()[:24]
        cached = self.cache / f"{key}.json"
        if cached.exists():
            return json.loads(cached.read_text())
        request_url, headers = (
            full,
            {"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        if auth == "genius":
            headers["Authorization"] = "Bearer " + self.secrets["genius"]
        elif auth == "discogs":
            headers["Authorization"] = "Discogs token=" + self.secrets["discogs"]
        host = urllib.parse.urlparse(url).hostname or ""
        for attempt in range(6):
            wait = SPACING.get(host, DEFAULT_SPACING) - (
                time.monotonic() - self.last.get(host, 0)
            )
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.monotonic()
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(request_url, headers=headers), timeout=30
                ) as response:
                    body = json.load(response)
                break
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    body = None
                    break
                if error.code in (429, 500, 502, 503) and attempt < 5:
                    time.sleep(2 * 2**attempt)
                    continue
                raise
        else:  # pragma: no cover - the loop always breaks or raises
            raise RuntimeError(full)
        # MusicBrainz reports overload in a 200-like JSON error.
        if isinstance(body, dict) and "busy" in str(body.get("error", "")):
            time.sleep(5)
            return self.get(url, params, auth)
        cached.write_text(json.dumps(body))
        return body


def load_secrets() -> dict[str, str]:
    found: dict[str, str] = {}
    if TOKENS.exists():
        for line in TOKENS.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "GENIUS_TOKEN" and value.strip():
                found["genius"] = value.strip()
            elif name.strip() == "DISCOGS_TOKEN" and value.strip():
                found["discogs"] = value.strip()
    return found


def lyrics(fetch: Fetcher, song: dict[str, Any]) -> dict[str, Any] | None:
    primary = sources.artists(song["artist"])[0]
    exact = fetch.get(
        "https://lrclib.net/api/get",
        {
            "artist_name": primary,
            "track_name": song["title"],
            "album_name": song["album"],
            "duration": song["duration"],
        },
    )
    candidates = [exact] if exact else []
    candidates += (
        fetch.get(
            "https://lrclib.net/api/search",
            {"track_name": song["title"], "artist_name": primary},
        )
        or []
    )
    entry = sources.pick_lrclib(candidates, song)
    if entry is None:
        return None
    return {
        "source": f"https://lrclib.net/api/get/{entry['id']}",
        "duration": entry["duration"],
        "synced": sources.parse_lrc(entry["syncedLyrics"]),
    }


def musicbrainz(fetch: Fetcher, song: dict[str, Any]) -> dict[str, Any] | None:
    base = "https://musicbrainz.org/ws/2/"
    if song.get("isrc"):
        found = fetch.get(base + f"isrc/{song['isrc']}", {"fmt": "json"}) or {}
        recordings = found.get("recordings", [])
    else:
        query = f'recording:"{song["title"]}" AND artist:"{sources.artists(song["artist"])[0]}"'
        recordings = (
            fetch.get(base + "recording/", {"query": query, "fmt": "json", "limit": 25})
            or {}
        ).get("recordings", [])
    chosen = sources.pick_recording(recordings, song)
    if chosen is None:
        return None
    recording = fetch.get(
        base + f"recording/{chosen['id']}",
        {
            "fmt": "json",
            "inc": "artist-credits+artist-rels+recording-rels+work-rels+work-level-rels+genres+tags",
        },
    )
    facts = sources.mb_facts(recording)
    facts["source"] = f"https://musicbrainz.org/recording/{chosen['id']}"
    return facts


def genius(fetch: Fetcher, song: dict[str, Any]) -> dict[str, Any] | None:
    if "genius" not in fetch.secrets:
        return None
    hits = (
        (
            fetch.get(
                "https://api.genius.com/search",
                {"q": f"{song['title']} {sources.artists(song['artist'])[0]}"},
                auth="genius",
            )
            or {}
        )
        .get("response", {})
        .get("hits", [])
    )
    hit = sources.pick_genius(hits, song)
    if hit is None:
        return None
    detail = fetch.get(
        f"https://api.genius.com/songs/{hit['id']}",
        {"text_format": "plain"},
        auth="genius",
    )["response"]["song"]
    referents = (
        (
            fetch.get(
                "https://api.genius.com/referents",
                {"song_id": hit["id"], "text_format": "plain", "per_page": 50},
                auth="genius",
            )
            or {}
        )
        .get("response", {})
        .get("referents", [])
    )
    return sources.genius_facts(detail, referents)


def discogs(fetch: Fetcher, song: dict[str, Any]) -> dict[str, Any] | None:
    if "discogs" not in fetch.secrets:
        return None
    album = re.sub(r'^"|"$', "", song["album"])
    found = (
        fetch.get(
            "https://api.discogs.com/database/search",
            {
                "artist": sources.artists(song["artist"])[0],
                "release_title": album,
                "type": "master",
            },
            auth="discogs",
        )
        or {}
    ).get("results", [])
    for result in found[:3]:
        master = fetch.get(
            f"https://api.discogs.com/masters/{result['id']}", auth="discogs"
        )
        if not master or not master.get("main_release"):
            continue
        release = fetch.get(
            f"https://api.discogs.com/releases/{master['main_release']}", auth="discogs"
        )
        facts = sources.discogs_facts(release or {}, song)
        if facts:
            return facts
    return None


def wikipedia(fetch: Fetcher, song: dict[str, Any]) -> dict[str, Any] | None:
    api = "https://en.wikipedia.org/w/api.php"
    results = (
        (
            fetch.get(
                api,
                {
                    "action": "query",
                    "list": "search",
                    "srsearch": f'"{song["title"]}" {sources.artists(song["artist"])[0]} song',
                    "format": "json",
                    "srlimit": 8,
                },
            )
            or {}
        )
        .get("query", {})
        .get("search", [])
    )
    title = sources.pick_wikipedia(results, song)
    if title is None:
        return None
    pages = fetch.get(
        api,
        {
            "action": "query",
            "prop": "extracts",
            "explaintext": 1,
            "exsectionformat": "wiki",
            "titles": title,
            "format": "json",
        },
    )["query"]["pages"]
    extract = next(iter(pages.values())).get("extract", "")
    return {
        "source": "https://en.wikipedia.org/wiki/"
        + urllib.parse.quote(title.replace(" ", "_")),
        "licence": "CC BY-SA 4.0",
        "sections": sources.wiki_sections(extract),
    }


def cover(fetch: Fetcher, song: dict[str, Any]) -> dict[str, Any] | None:
    """The album cover (Deezer), saved beside the enrichment as
    <slug>.cover.jpg for the director to look at. Prefers a release of the
    corpus album: ISRC lookups often land on a single or a compilation
    (Redbone on "Nova Tunes 3.5")."""
    candidates = []
    if song.get("isrc"):
        hit = fetch.get(f"https://api.deezer.com/track/isrc:{song['isrc']}")
        if isinstance(hit, dict) and "error" not in hit:
            candidates.append(hit)
    found = (
        fetch.get(
            "https://api.deezer.com/search",
            {
                "q": f'artist:"{sources.artists(song["artist"])[0]}" track:"{song["title"]}"'
            },
        )
        or {}
    )
    candidates += [
        t
        for t in found.get("data", [])
        if sources.same_title(t.get("title", ""), song["title"])
        and sources.shares_artist(
            t.get("artist", {}).get("name", ""), sources.artists(song["artist"])
        )
    ]
    album_name = sources.normalize(song["album"])
    track = next(
        (
            t
            for t in candidates
            if sources.normalize(t.get("album", {}).get("title", "")) == album_name
        ),
        candidates[0] if candidates else None,
    )
    album = (track or {}).get("album") or {}
    url = album.get("cover_xl") or album.get("cover_big")
    if not url:
        return None
    target = fetch.cache.parent / f"{slug(song)}.cover.jpg"
    if not target.exists() or fetch.refresh_covers:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as response:
            target.write_bytes(response.read())
    return {
        "source": f"https://www.deezer.com/album/{album.get('id')}",
        "album": album.get("title"),
        "image": target.name,
    }


def slug(song: dict[str, Any]) -> str:
    return "-".join(sources.normalize(song["title"]).split()) or "song"


GATHERERS = {
    "lyrics": lyrics,
    "musicbrainz": musicbrainz,
    "genius": genius,
    "discogs": discogs,
    "wikipedia": wikipedia,
    "cover": cover,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--only")
    args = parser.parse_args(argv)
    fetch = Fetcher(args.out / "cache", load_secrets())
    fetch.refresh_covers = True
    for song in json.loads(CORPUS.read_text()):
        if args.only and sources.normalize(args.only) != sources.normalize(
            song["title"]
        ):
            continue
        record: dict[str, Any] = {
            "song": song,
            "retrieved": datetime.now(UTC).date().isoformat(),
        }
        for name, gather in GATHERERS.items():
            try:
                record[name] = gather(fetch, song)
            except Exception as error:  # noqa: BLE001 - one source must not end the run
                record[name] = {"error": f"{type(error).__name__}: {error}"[:300]}
        (args.out / f"{slug(song)}.enrichment.json").write_text(
            json.dumps(record, indent=2)
        )
        found = [n for n in GATHERERS if record[n] and "error" not in record[n]]
        failed = [n for n in GATHERERS if record[n] and "error" in record[n]]
        print(
            f"{song['title']}: {', '.join(found) or 'nothing'}"
            + (f" (failed: {', '.join(failed)})" if failed else "")
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
