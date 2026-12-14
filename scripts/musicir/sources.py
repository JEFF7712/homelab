"""Pure parsing and matching for song metadata from public sources.

Each function turns one source's JSON (or text) into the facts the director
uses, and decides whether a candidate is the recording we analysed. No I/O,
so tests run offline; enrich.py does the fetching.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# LRCLIB and Discogs durations are whole seconds; a different edit differs
# by more.
DURATION_TOLERANCE = 2.0
LRC_LINE = re.compile(r"^\[(\d+):(\d+(?:\.\d+)?)\]\s?(.*)$")
# Wikipedia sections worth handing a lighting director, by heading.
WIKI_SECTIONS = (
    "background",
    "recording",
    "production",
    "composition",
    "music",
    "lyrics",
    "music video",
    "live performances",
    "critical reception",
)
WIKI_SECTION_CHARS = 1800
BORROWS = ("samples", "interpolates", "cover_of", "remix_of")


def normalize(text: str) -> str:
    """Lowercase ASCII words only: accents, punctuation and feat. tails gone."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.split(r"\s[\(\[]?(?:feat\.?|ft\.?|featuring|with)\s", text.lower())[0]
    text = re.sub(r"[\(\[].*?[\)\]]", " ", text)
    return " ".join(re.findall(r"[a-z0-9]+", text))


def artists(credit: str) -> list[str]:
    return [a.strip() for a in re.split(r",|&| x | and ", credit) if a.strip()]


def same_title(left: str, right: str) -> bool:
    return normalize(left) == normalize(right)


def shares_artist(credit: str, names: list[str]) -> bool:
    wanted = {normalize(a) for a in artists(credit)}
    return any(normalize(n) in wanted for n in names)


def parse_lrc(text: str) -> list[dict[str, Any]]:
    """Synced lyrics as [{t, line}], in time order; blank lines mark gaps."""
    lines = []
    for raw in text.splitlines():
        match = LRC_LINE.match(raw.strip())
        if match:
            minutes, seconds, words = match.groups()
            lines.append(
                {
                    "t": round(int(minutes) * 60 + float(seconds), 2),
                    "line": words.strip(),
                }
            )
    return sorted(lines, key=lambda row: row["t"])


def pick_lrclib(
    candidates: list[dict[str, Any]], song: dict[str, Any]
) -> dict[str, Any] | None:
    """The synced entry for this title and artist whose duration matches."""
    names = artists(song["artist"])
    fitting = [
        c
        for c in candidates
        if c.get("syncedLyrics")
        and same_title(c.get("trackName", ""), song["title"])
        and shares_artist(c.get("artistName", ""), names)
        and abs(float(c.get("duration") or 0) - song["duration"]) <= DURATION_TOLERANCE
    ]
    return min(
        fitting, key=lambda c: abs(c["duration"] - song["duration"]), default=None
    )


def pick_recording(
    recordings: list[dict[str, Any]], song: dict[str, Any]
) -> dict[str, Any] | None:
    """The MusicBrainz recording closest to our file's length (within 3 s)."""
    timed = [r for r in recordings if r.get("length")]
    best = min(
        timed, key=lambda r: abs(r["length"] / 1000 - song["duration"]), default=None
    )
    if best is None or abs(best["length"] / 1000 - song["duration"]) > 3:
        return None
    return best


def mb_facts(recording: dict[str, Any]) -> dict[str, Any]:
    """Performers (with instruments), producers, writers and samples."""
    credits, samples, writers = [], [], []
    for rel in recording.get("relations", []):
        kind = rel.get("type", "")
        if rel.get("artist"):
            credits.append(
                {
                    "role": kind,
                    "name": rel["artist"]["name"],
                    "attributes": rel.get("attributes", []),
                }
            )
        # Only what this recording samples, not the songs that sample it.
        elif (
            rel.get("recording")
            and "sampl" in kind
            and rel.get("direction") != "backward"
        ):
            sampled = rel["recording"]
            samples.append(
                {
                    "title": sampled.get("title"),
                    "artist": " ".join(
                        c.get("name", "") + c.get("joinphrase", "")
                        for c in sampled.get("artist-credit", [])
                    ).strip(),
                    "direction": rel.get("direction"),
                }
            )
        elif rel.get("work"):
            for work_rel in rel["work"].get("relations", []):
                if work_rel.get("artist") and work_rel.get("type") in (
                    "composer",
                    "lyricist",
                    "writer",
                ):
                    writers.append(work_rel["artist"]["name"])
    return {
        "mbid": recording.get("id"),
        "credits": credits,
        "samples": samples,
        "writers": sorted(set(writers)),
        "genres": [g["name"] for g in recording.get("genres", [])],
        "tags": [
            t["name"]
            for t in sorted(recording.get("tags", []), key=lambda t: -t.get("count", 0))
        ],
    }


def pick_genius(
    hits: list[dict[str, Any]], song: dict[str, Any]
) -> dict[str, Any] | None:
    """The first Genius search hit with our title and one of our artists."""
    names = artists(song["artist"])
    for hit in hits:
        result = hit.get("result", {})
        if same_title(result.get("title", ""), song["title"]) and shares_artist(
            result.get("primary_artist", {}).get("name", "")
            + ","
            + result.get("artist_names", ""),
            names,
        ):
            return result
    return None


def genius_facts(
    song_json: dict[str, Any], referents: list[dict[str, Any]]
) -> dict[str, Any]:
    """Song background and the annotated lyric fragments (meaning per line)."""
    description = (song_json.get("description") or {}).get("plain", "").strip()
    # What this song borrows; later songs that borrow from it are noise here.
    relations = [
        {
            "type": rel["relationship_type"],
            "songs": [s["full_title"] for s in rel.get("songs", [])],
        }
        for rel in song_json.get("song_relationships", [])
        if rel.get("songs") and rel.get("relationship_type") in BORROWS
    ]
    annotations = []
    for ref in referents:
        notes = [
            (a.get("body") or {}).get("plain", "").strip()
            for a in ref.get("annotations", [])
            if a.get("verified")
            or a.get("votes_total", 0) >= 3
            or a.get("state") == "accepted"
        ]
        notes = [n for n in notes if n]
        if notes and ref.get("fragment"):
            annotations.append({"fragment": ref["fragment"], "note": notes[0][:800]})
    return {
        "genius_id": song_json.get("id"),
        "url": song_json.get("url"),
        "description": description[:3000] if description != "?" else "",
        "release_date": song_json.get("release_date"),
        "producers": [a["name"] for a in song_json.get("producer_artists", [])],
        "writers": [a["name"] for a in song_json.get("writer_artists", [])],
        "featured": [a["name"] for a in song_json.get("featured_artists", [])],
        "custom_performances": [
            {"label": p["label"], "artists": [a["name"] for a in p.get("artists", [])]}
            for p in song_json.get("custom_performances", [])
        ],
        "relationships": relations,
        "annotations": annotations,
    }


def track_numbers(spec: str) -> set[str]:
    """Discogs 'tracks' scopes ('9', '1 to 5', 'A1, B2', '3-4') as positions."""
    found: set[str] = set()
    for part in re.split(r",\s*", spec or ""):
        part = part.strip()
        span = re.match(r"^(\d+)\s*(?:to|-)\s*(\d+)$", part)
        if span:
            found.update(str(n) for n in range(int(span[1]), int(span[2]) + 1))
        elif part:
            found.add(part)
    return found


def discogs_facts(
    release: dict[str, Any], song: dict[str, Any]
) -> dict[str, Any] | None:
    """Credits that apply to our track on a Discogs release, plus styles."""
    track = next(
        (
            t
            for t in release.get("tracklist", [])
            if same_title(t.get("title", ""), song["title"])
        ),
        None,
    )
    if track is None:
        return None
    position = track.get("position", "")
    credits = [
        {
            "role": c.get("role", ""),
            "name": re.sub(r"\s\(\d+\)$", "", c.get("name", "")),
        }
        for c in track.get("extraartists", [])
    ]
    for c in release.get("extraartists", []):
        if position and position in track_numbers(c.get("tracks", "")):
            credits.append(
                {
                    "role": c.get("role", ""),
                    "name": re.sub(r"\s\(\d+\)$", "", c.get("name", "")),
                }
            )
    return {
        "release_id": release.get("id"),
        "url": release.get("uri"),
        "position": position,
        "genres": release.get("genres", []),
        "styles": release.get("styles", []),
        "credits": credits,
    }


def pick_wikipedia(results: list[dict[str, Any]], song: dict[str, Any]) -> str | None:
    """A Wikipedia search hit that is this song's own article."""
    for result in results:
        title = result.get("title", "")
        base = re.sub(r"\s*\(.*\)$", "", title)
        if same_title(base, song["title"]) and (
            title == base
            or "song" in title.lower()
            or shares_artist(title, artists(song["artist"]))
        ):
            return title
    return None


def wiki_sections(extract: str) -> dict[str, str]:
    """The lead and the lighting-relevant sections of a plaintext extract
    (exsectionformat=wiki: '== Heading ==' lines)."""
    sections: dict[str, str] = {}
    heading = "summary"
    body: list[str] = []

    def keep() -> None:
        text = "\n".join(body).strip()
        name = heading.lower()
        if text and (
            name == "summary" or any(name.startswith(w) for w in WIKI_SECTIONS)
        ):
            sections[heading] = text[:WIKI_SECTION_CHARS]

    for line in extract.splitlines():
        match = re.match(r"^(=+)\s*(.*?)\s*\1$", line.strip())
        if match:
            keep()
            heading, body = match[2], []
        else:
            body.append(line)
    keep()
    return sections
