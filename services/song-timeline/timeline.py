"""Song timelines for Music Mode choreography.

Pure functions only: the analyzer supplies All-In-One's beats, downbeats
and labelled segments, the low-band (drums and bass stems) energy of each
beat, and the mix's onset envelope. This module turns them into the
timeline Home Assistant's music_director schedules cues from: sections,
drops with the bar that builds into them, and a compact onset envelope the
director matches against LedFx's live feed to find the play position.

Standard library only, so the tests run anywhere.
"""

from __future__ import annotations

import base64
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 1
ENVELOPE_FPS = 50

# Harmonix labels All-In-One emits; start and end mark silence.
LABELS = frozenset(
    {
        "start",
        "end",
        "intro",
        "outro",
        "break",
        "bridge",
        "inst",
        "solo",
        "verse",
        "chorus",
    }
)

# A drop: the low band over the next DROP_AHEAD beats is at least
# DROP_RATIO times the BUILD_BEATS before it, and loud for the song (at least
# DROP_LOUD of its 90th percentile beat), on a downbeat. Drops sit at least
# DROP_SPACING seconds apart; the strongest wins.
DROP_AHEAD = 4
BUILD_BEATS = 8
DROP_RATIO = 1.8
DROP_LOUD = 0.6
DROP_SPACING = 30.0
# Strength 0 at DROP_RATIO, 1 at DROP_RATIO + STRENGTH_SPAN.
STRENGTH_SPAN = 2.2


@dataclass(frozen=True)
class Section:
    start: float
    end: float
    label: str


@dataclass(frozen=True)
class Drop:
    time: float
    # The downbeat a bar before the drop: the build-up cue starts here.
    build_start: float
    strength: float


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _percentile(values: Sequence[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


def sections(segments: Sequence[Section]) -> list[Section]:
    """Segments in time order with unknown labels dropped and zero-length
    ones removed."""
    return [
        s
        for s in sorted(segments, key=lambda s: s.start)
        if s.label in LABELS and s.end > s.start
    ]


def find_drops(
    beats: Sequence[float],
    downbeats: Sequence[float],
    beat_energy: Sequence[float],
) -> list[Drop]:
    """Drops from the low band's energy per beat (beat_energy[i] covers
    beats[i] to beats[i + 1])."""
    if len(beats) != len(beat_energy):
        raise ValueError("beat_energy needs one value per beat")
    downbeat_set = {round(t, 3) for t in downbeats}
    loud = _percentile(beat_energy, 0.9) * DROP_LOUD
    candidates: list[Drop] = []
    for index in range(BUILD_BEATS, len(beats) - DROP_AHEAD + 1):
        if round(beats[index], 3) not in downbeat_set:
            continue
        before = _mean(beat_energy[index - BUILD_BEATS : index])
        after = _mean(beat_energy[index : index + DROP_AHEAD])
        if after < loud or after < DROP_RATIO * max(before, 1e-9):
            continue
        ratio = after / max(before, 1e-9)
        strength = min(1.0, (ratio - DROP_RATIO) / STRENGTH_SPAN)
        previous = [t for t in downbeats if t < beats[index]]
        build_start = previous[-1] if previous else beats[index - BUILD_BEATS // 2]
        candidates.append(Drop(beats[index], build_start, round(strength, 3)))
    chosen: list[Drop] = []
    for drop in sorted(candidates, key=lambda d: d.strength, reverse=True):
        if all(abs(drop.time - other.time) >= DROP_SPACING for other in chosen):
            chosen.append(drop)
    return sorted(chosen, key=lambda d: d.time)


def encode_envelope(onsets: Sequence[float]) -> str:
    """Onset strengths at ENVELOPE_FPS as base64 bytes, scaled so the 99th
    percentile is 255."""
    top = _percentile(onsets, 0.99) or 1.0
    data = bytes(min(255, max(0, round(255 * value / top))) for value in onsets)
    return base64.b64encode(data).decode("ascii")


def decode_envelope(encoded: str) -> list[int]:
    return list(base64.b64decode(encoded))


def build(
    *,
    path: str,
    duration: float,
    bpm: float,
    beats: Sequence[float],
    downbeats: Sequence[float],
    segments: Sequence[Section],
    beat_energy: Sequence[float],
    onsets: Sequence[float],
) -> dict[str, Any]:
    """The stored timeline for one song."""
    return {
        "version": SCHEMA_VERSION,
        "path": path,
        "duration": round(duration, 3),
        "bpm": round(bpm),
        "beats": [round(t, 3) for t in beats],
        "downbeats": [round(t, 3) for t in downbeats],
        "sections": [
            {"start": round(s.start, 3), "end": round(s.end, 3), "label": s.label}
            for s in sections(segments)
        ],
        "drops": [
            {"time": d.time, "build_start": d.build_start, "strength": d.strength}
            for d in find_drops(beats, downbeats, beat_energy)
        ],
        "envelope": {"fps": ENVELOPE_FPS, "data": encode_envelope(onsets)},
    }
