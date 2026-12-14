"""Per-song event streams and dense signals for Music Studio's effect
language (gitops/websites/music-studio/fx-*.js: since(name), until(name),
count(name), strength(name)).

    python -m scripts.musicir.events DATA

Writes DATA/<slug>.events.json for each corpus song with data:

    {"version": 1, "duration": s,
     "events": {name: [[seconds, strength 0-1], ...]},
     "signals": {"fps": 100, name: "<base64 uint8>"}}

Audio events and signals come from extract.py (<slug>.audio-events.json);
structure from the timeline and layers.py. Times are seconds, sorted, with
duplicates of one name within MERGE_SECONDS merged; no text. Names follow
the agreement with the effect language: kick, snare, hat, bass, vocal,
other, hit, phrase, phrase_end (audio); bar, drop, build, section, stop,
surge, lyric (structure).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from scripts.musicir import document, layers, sources

MERGE_SECONDS = 0.03
NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def merge(points: list[list[float]]) -> list[list[float]]:
    """Sorted [time, strength] with points closer than MERGE_SECONDS joined
    (the stronger strength kept)."""
    out: list[list[float]] = []
    for time, strength in sorted(points):
        if out and time - out[-1][0] < MERGE_SECONDS:
            out[-1][1] = max(out[-1][1], strength)
        else:
            out.append([round(float(time), 3), round(float(strength), 2)])
    return out


def structure(
    timeline: dict[str, Any],
    grid: layers.Grid,
    sections: list[layers.Section],
    moments: list[layers.Moment],
    lyrics: dict[str, Any] | None,
) -> dict[str, list[list[float]]]:
    found: dict[str, list[list[float]]] = {
        # A bar starting a section counts double.
        "bar": [
            [b.start, 1.0 if any(s.first_bar == b.number for s in sections) else 0.6]
            for b in grid.bars
        ],
        "drop": [],
        "build": [],
        # A new part is stronger than a return of one already heard.
        "section": [
            [s.start, 1.0 if s.group.rstrip("'").endswith("1") else 0.6]
            for s in sections
        ],
        "stop": [],
        "surge": [],
        "lyric": [
            [row["t"], 1.0]
            for row in (lyrics or {}).get("synced", [])
            if row.get("line")
        ],
    }
    for d in timeline.get("drops") or []:
        if d["strength"] < 0.2:
            continue
        found["drop"].append([d["time"], d["strength"]])
        if d.get("build_start") is not None and d["build_start"] < d["time"]:
            found["build"].append([d["build_start"], d["strength"]])
    for m in moments:
        for kind in m.kind.split(" + "):
            if kind in ("stop", "surge"):
                found[kind].append([m.time, m.salience])
    return found


def build(song: dict[str, Any], audio: dict[str, Any]) -> dict[str, Any]:
    events = dict(audio.get("events", {}))
    events.update(
        structure(
            song["timeline"],
            song["grid"],
            song["sections"],
            song["moments"],
            song["enrichment"].get("lyrics"),
        )
    )
    for name in events:
        if not NAME.match(name):
            raise ValueError(f"event name {name!r} is not ^[a-z][a-z0-9_]*$")
    return {
        "version": 1,
        "duration": song["timeline"]["duration"],
        "events": {name: merge(points) for name, points in sorted(events.items())},
        "signals": audio.get("signals", {}),
    }


def main(argv: list[str]) -> int:
    data = Path(argv[0])
    corpus = json.loads(Path(__file__).with_name("corpus.json").read_text())
    for entry in corpus:
        slug = "-".join(sources.normalize(entry["title"]).split())
        audio_path = data / f"{slug}.audio-events.json"
        if not audio_path.exists():
            print(f"{entry['title']}: no audio events")
            continue
        song = document.load(data, entry["title"])
        result = build(song, json.loads(audio_path.read_text()))
        (data / f"{slug}.events.json").write_text(json.dumps(result))
        counts = ", ".join(f"{k} {len(v)}" for k, v in result["events"].items())
        print(f"{entry['title']}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
