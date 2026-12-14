"""Per-song event streams and dense signals for Music Studio's effect
language (gitops/websites/music-studio/fx-*.js: since(name), until(name),
count(name), strength(name)).

    python -m scripts.musicir.events DATA

Writes DATA/<slug>.events.json for each corpus song with data:

    {"version": 1, "duration": s,
     "events": {name: [[seconds, strength 0-1], ...]},
     "signals": {"fps": 100, name: "<base64 uint8>"}}

Audio events and signals come from extract.py (<slug>.audio-events.json),
kick, snare and hat from its drum envelopes (<slug>.drums.npz);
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

import numpy as np

from scripts.musicir import document, layers, sources

MERGE_SECONDS = 0.03
# Drum onsets: a local maximum of the drums stem's onset envelope (within
# PEAK_SECONDS) at least ONSET_MIN of its 95th percentile and LOCAL_RISE
# times its mean over the surrounding LOCAL_SECONDS, HIT_GAP apart.
PEAK_SECONDS = 0.03
ONSET_MIN = 0.25
LOCAL_SECONDS = 0.5
LOCAL_RISE = 1.3
HIT_GAP = 0.05
# Each onset is a kick, snare and/or hat when that band's flux, just after
# it, reaches BAND_MIN of the band's 95th percentile; a snare also needs
# its band to rise more than the kick band (kick harmonics reach it).
BAND_MIN = 0.4
SNARE_OVER_KICK = 0.8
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


def _local_maxima(envelope: np.ndarray, fps: float) -> np.ndarray:
    scale = float(np.percentile(envelope, 95)) or 1.0
    half = max(1, round(PEAK_SECONDS * fps))
    local = max(1, round(LOCAL_SECONDS * fps))
    padded = np.pad(envelope, half, mode="edge")
    window = np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1)
    is_peak = envelope >= window.max(axis=1)
    mean = np.convolve(envelope, np.ones(2 * local + 1) / (2 * local + 1), mode="same")
    candidates = np.flatnonzero(
        is_peak & (envelope >= ONSET_MIN * scale) & (envelope >= LOCAL_RISE * mean)
    )
    kept: list[int] = []
    for frame in candidates:
        if not kept or frame - kept[-1] >= HIT_GAP * fps:
            kept.append(int(frame))
        elif envelope[frame] > envelope[kept[-1]]:
            kept[-1] = int(frame)
    return np.array(kept, dtype=int)


def drum_hits(drums: dict[str, np.ndarray]) -> dict[str, list[list[float]]]:
    """Kick, snare and hat hits from the drums stem's onset envelope and
    band flux (extract.py's <sha>.drums.npz)."""
    fps = float(drums["fps"])
    onset = np.asarray(drums["onset"], dtype=np.float64)
    bands = {
        k: np.asarray(drums[k], dtype=np.float64) for k in ("kick", "snare", "hat")
    }
    frames = _local_maxima(onset, fps)
    # Each band at each onset, against that band's typical strong hit: its
    # 95th percentile over the onsets, not over every frame (a sparse part's
    # frames are mostly silence).
    at = {
        k: np.array([v[max(0, f - 1) : f + 3].max() for f in frames])
        for k, v in bands.items()
    }
    scale = {
        k: (float(np.percentile(v, 95)) if v.size else 0.0) or 1.0
        for k, v in at.items()
    }
    found: dict[str, list[list[float]]] = {"kick": [], "snare": [], "hat": []}
    for i, frame in enumerate(frames):
        rise = {k: float(at[k][i]) / scale[k] for k in bands}
        t = round(float(frame) / fps, 3)
        if rise["kick"] >= BAND_MIN:
            found["kick"].append([t, round(min(1.0, rise["kick"]), 2)])
        if (
            rise["snare"] >= BAND_MIN
            and rise["snare"] >= SNARE_OVER_KICK * rise["kick"]
        ):
            found["snare"].append([t, round(min(1.0, rise["snare"]), 2)])
        if rise["hat"] >= BAND_MIN:
            found["hat"].append([t, round(min(1.0, rise["hat"]), 2)])
    return found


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


def build(
    song: dict[str, Any],
    audio: dict[str, Any],
    drums: dict[str, np.ndarray] | None = None,
) -> dict[str, Any]:
    events = dict(audio.get("events", {}))
    if drums is not None:
        events.update(drum_hits(drums))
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
        drums_path = data / f"{slug}.drums.npz"
        drums = dict(np.load(drums_path)) if drums_path.exists() else None
        result = build(song, json.loads(audio_path.read_text()), drums)
        (data / f"{slug}.events.json").write_text(json.dumps(result))
        counts = ", ".join(f"{k} {len(v)}" for k, v in result["events"].items())
        print(f"{entry['title']}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
