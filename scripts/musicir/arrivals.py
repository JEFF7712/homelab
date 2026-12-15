"""Arrivals: the downbeats where the music lands, which a drop, a slam or a
palette change belongs on.

A detected section can start a bar or more before the music lands (in We
Found Love the drop's section starts four beats before the bass comes in;
in STARGAZING the beat switch's section starts where the voice drops out,
three seconds before the drums), so shows placed on section starts give
their big moment away early. An arrival is one of

    the timeline's drop detector (strength 0.2 or more)
    the drums or bass coming in (layers.atomic_moments)
    the drums and bass together jumping JUMP_DB or more between the two bars
    before a downbeat and the two after (a drop where both already played)

snapped to the downbeat, one per bar. Pure numpy: tests run it on synthetic
features.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from scripts.musicir import layers

# Smaller lifts in the low end happen at most verse starts.
JUMP_DB = 15.0
JUMP_BARS = 2
# A section start this close before or after an arrival gets a note.
NEAR_BARS = 1


@dataclass(frozen=True)
class Arrival:
    time: float
    bar: int
    what: str
    strength: float


def low_end(features: dict[str, np.ndarray]) -> np.ndarray:
    """Per-beat drums and bass together, in dB."""
    drums = 10 ** (np.asarray(features["drums_rms_db"], dtype=np.float64) / 10)
    bass = 10 ** (np.asarray(features["bass_rms_db"], dtype=np.float64) / 10)
    return 10 * np.log10(drums + bass + 1e-12)


def find(
    atomic: list[layers.Moment], g: layers.Grid, features: dict[str, np.ndarray]
) -> list[Arrival]:
    found: dict[int, tuple[list[str], float]] = {}

    def add(time: float, what: str, strength: float) -> None:
        bar = g.bar_at(time + 0.05)
        # A detector a little early for its downbeat still means that bar.
        if bar.number < len(g.bars) and g.bars[bar.number].start - time < 0.15:
            bar = g.bars[bar.number]
        names, best = found.get(bar.number, ([], 0.0))
        if what not in names:
            names.append(what)
        found[bar.number] = (names, max(best, strength))

    for m in atomic:
        if m.kind == "drop":
            add(m.time, "drop", 1.0)
        elif m.kind in ("drums in", "bass in"):
            add(m.time, m.kind, 0.8)
    bars = layers.bar_means(low_end(features), g)
    jumps = [
        bars[b : b + JUMP_BARS].mean() - bars[b - JUMP_BARS : b].mean()
        for b in range(JUMP_BARS, len(bars) - JUMP_BARS + 1)
    ]
    for k, jump in enumerate(jumps):
        # One per run of bars: a two-bar comparison also lifts its neighbours.
        if jump >= JUMP_DB and jump >= max(jumps[max(0, k - 1) : k + 2]):
            b = k + JUMP_BARS
            add(g.bars[b].start, f"drums and bass +{jump:.0f} dB", min(1.0, jump / 24))
    out = []
    for number, (names, strength) in sorted(found.items()):
        bar = g.bars[number - 1]
        # A jump measured over two bars can also fire a bar either side of a
        # named arrival; keep the named one.
        if not any(n.endswith(" in") or n == "drop" for n in names) and any(
            abs(number - other) == 1
            and any(n.endswith(" in") or n == "drop" for n in found[other][0])
            for other in found
        ):
            continue
        out.append(Arrival(bar.start, number, " + ".join(names), round(strength, 2)))
    return out


def section_notes(
    arrivals: list[Arrival], sections: list[layers.Section], g: layers.Grid
) -> list[str]:
    """Section starts that sit near, but not on, an arrival."""
    notes = []
    for s in sections:
        for a in arrivals:
            gap = a.bar - s.first_bar
            if gap != 0 and abs(gap) <= NEAR_BARS:
                beats = (
                    g.bars[a.bar - 1].first_beat - g.bars[s.first_bar - 1].first_beat
                )
                notes.append(
                    f"{s.id} starts at [{g.bars[s.first_bar - 1].first_beat}] but the music"
                    f" lands at [{g.bars[a.bar - 1].first_beat}] ({a.what},"
                    f" {abs(beats)} beats {'later' if beats > 0 else 'earlier'})"
                )
    return notes
