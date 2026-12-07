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

# 2: per-stem loudness (stems) and the half-time tempo fix (tempo_doubled).
SCHEMA_VERSION = 2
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


# Stem loudness frames per second: enough for swells and vocal entries, not
# for single hits (LedFx reacts to those itself).
STEM_FPS = 10
STEM_NAMES = ("drums", "bass", "vocals", "other")


def encode_stems(levels: dict[str, Sequence[float]]) -> dict[str, Any]:
    """RMS loudness per stem at STEM_FPS as base64 bytes, all on one scale
    (the loudest stem's 99th percentile is 255), so stems compare: a vocal
    at 40 is quieter than drums at 200."""
    top = max((_percentile(v, 0.99) for v in levels.values() if v), default=0.0)
    top = top or 1.0
    encoded: dict[str, Any] = {"fps": STEM_FPS}
    for name in STEM_NAMES:
        values = levels.get(name, ())
        data = bytes(min(255, max(0, round(255 * v / top))) for v in values)
        encoded[name] = base64.b64encode(data).decode("ascii")
    return encoded


# All-In-One sometimes counts half-time (Ken Carson at 71 BPM, really about
# 142). Below DOUBLE_BELOW_BPM, when the drums hit between the beats nearly as
# hard as on them, the half-beats are beats too.
DOUBLE_BELOW_BPM = 100.0
OFFBEAT_RATIO = 0.6


def undouble(
    beats: Sequence[float],
    bpm: float,
    on_beat: Sequence[float],
    off_beat: Sequence[float],
) -> tuple[list[float], float, bool]:
    """(beats, bpm, doubled): on_beat[i] is the drums' onset strength at
    beats[i], off_beat[i] halfway to the next beat (one fewer than beats).
    Downbeats are unchanged: bars stay bars."""
    if (
        bpm <= 0
        or bpm >= DOUBLE_BELOW_BPM
        or len(beats) < 8
        or len(off_beat) != len(beats) - 1
        or _mean(off_beat) < OFFBEAT_RATIO * max(_mean(on_beat), 1e-9)
    ):
        return list(beats), bpm, False
    doubled: list[float] = []
    for first, second in zip(beats, beats[1:]):
        doubled += [first, (first + second) / 2]
    doubled.append(beats[-1])
    return doubled, bpm * 2, True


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
    stems: dict[str, Sequence[float]] | None = None,
    tempo_beats: Sequence[float] | None = None,
    tempo_bpm: float | None = None,
) -> dict[str, Any]:
    """The stored timeline for one song. Drops come from beats (the grid
    beat_energy was measured on); tempo_beats and tempo_bpm, when given,
    replace them in the output (the half-time fix)."""
    doubled = tempo_beats is not None
    return {
        "version": SCHEMA_VERSION,
        "path": path,
        "duration": round(duration, 3),
        "bpm": round(tempo_bpm if tempo_bpm is not None else bpm),
        "tempo_doubled": doubled,
        "beats": [round(t, 3) for t in (tempo_beats if doubled else beats)],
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
        "stems": encode_stems(stems or {}),
    }
