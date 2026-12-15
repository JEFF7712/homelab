"""Per-song event streams and dense signals for Music Studio's effect
language (gitops/websites/music-studio/fx-*.js: since(name), until(name),
count(name), strength(name)).

    python -m scripts.musicir.events DATA

Writes DATA/<slug>.events.json for each corpus song with data:

    {"version": 1, "duration": s,
     "events": {name: [[seconds, strength 0-1], ...]},
     "signals": {"fps": 100, name: "<base64 uint8>"}}

The song-timeline service writes the events and signals
(services/song-timeline/eventstreams.py, GET /events; fetch_data copies them
as <slug>.service-events.json). This adds what the service cannot know: lyric
line starts and section strengths from repetition groups (layers.py), and
each section's drum groove and its breaks (groove.py), and the arrivals
where the music lands (arrivals.py).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from scripts.musicir import document, layers, sources

# The service's rules (services/song-timeline/eventstreams.py) are the one
# implementation: the served files and these research files must agree.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/song-timeline"))
import eventstreams

NAME = eventstreams.NAME
merge = eventstreams.merge


def research(
    sections: list[layers.Section], lyrics: dict[str, Any] | None
) -> dict[str, list[list[float]]]:
    """What the service cannot know: lyric line starts, and section strengths
    from repetition groups (1.0 for a part heard first, 0.6 for a return)
    rather than its label-based guess."""
    return {
        "section": [
            [s.start, 1.0 if s.group.rstrip("'").endswith("1") else 0.6]
            for s in sections
        ],
        "lyric": [
            [row["t"], 1.0]
            for row in (lyrics or {}).get("synced", [])
            if row.get("line")
        ],
    }


def build(song: dict[str, Any], service: dict[str, Any]) -> dict[str, Any]:
    """The service's events file with the research layers on top."""
    events = dict(service.get("events", {}))
    events.update(research(song["sections"], song["enrichment"].get("lyrics")))
    events.update(song.get("groove", {}))
    events["arrival"] = [[a.time, a.strength] for a in song.get("arrivals", [])]
    return eventstreams.document(
        song["timeline"]["duration"], events, service.get("signals", {})
    )


def main(argv: list[str]) -> int:
    data = Path(argv[0])
    corpus = json.loads(Path(__file__).with_name("corpus.json").read_text())
    for entry in corpus:
        slug = "-".join(sources.normalize(entry["title"]).split())
        service_path = data / f"{slug}.service-events.json"
        if not service_path.exists():
            print(f"{entry['title']}: no service events yet (GET /events queues them)")
            continue
        song = document.load(data, entry["title"])
        result = build(song, json.loads(service_path.read_text()))
        (data / f"{slug}.events.json").write_text(json.dumps(result))
        counts = ", ".join(f"{k} {len(v)}" for k, v in result["events"].items())
        print(f"{entry['title']}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
