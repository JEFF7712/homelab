"""Representation layers for one song, from its timeline, per-beat features
(extract.py) and public metadata (enrich.py). Pure numpy, no I/O.

Times are addressed musically as bar.beat (1-based, bars from the
timeline's downbeats) beside seconds and the zero-based beat index that
Music Studio scores use. Levels are described against the song itself
(percentiles), because a frontier director reasons better from "the
loudest passage of the song" than from an absolute dB figure.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

import numpy as np

STEMS = ("vocals", "drums", "bass", "other")
PITCHES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
# Krumhansl-Kessler key profiles.
MAJOR = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
)
MINOR = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
)
# A stem counts as playing in a bar within this many dB of its own loud level.
PRESENT_DB = 18.0
LEAD_DB = 6.0
# Sections whose bar-by-bar harmony and timbre match this well repeat.
REPEAT_SIMILARITY = 0.82
# Moments: a stop is the mix this far below the bars before it.
STOP_DB = 14.0
SURGE_DB = 5.0
LABEL_WORDS = {
    "energy": ("hushed", "soft", "moderate", "loud", "peak"),
    "density": ("sparse", "light", "steady", "busy", "dense"),
    "brightness": ("dark", "warm", "balanced", "bright", "brilliant"),
    "width": ("narrow", "focused", "open", "wide", "very wide"),
}


@dataclass
class Bar:
    number: int
    start: float
    end: float
    first_beat: int
    beats: int


@dataclass
class Grid:
    bpm: float
    beats: list[float]
    bars: list[Bar]
    meter: int
    pickup_beats: int
    irregular: list[int]

    def bar_at(self, time: float) -> Bar:
        for bar in reversed(self.bars):
            if bar.start <= time + 1e-6:
                return bar
        return self.bars[0]

    def address(self, time: float) -> str:
        """bar.beat for a time (beat within its bar, 1-based)."""
        if not self.beats or time < self.beats[0] - 0.05:
            return "pickup"
        beat = int(np.searchsorted(self.beats, time + 0.05, side="right")) - 1
        bar = self.bar_at(time)
        return f"{bar.number}.{max(1, beat - bar.first_beat + 1)}"

    def beat_index(self, time: float) -> int:
        return max(0, int(np.searchsorted(self.beats, time + 0.05, side="right")) - 1)


def grid(timeline: dict[str, Any]) -> Grid:
    beats = [float(b) for b in timeline["beats"]]
    downbeats = [float(d) for d in timeline.get("downbeats") or []]
    duration = float(timeline["duration"])
    if not downbeats:
        downbeats = beats[::4]
    firsts = [int(np.argmin([abs(b - d) for b in beats])) for d in downbeats]
    # Doubled tempo: All-In-One's downbeats stay on its own grid, so a bar
    # holds twice the beats; that is still one bar.
    bars = []
    for i, first in enumerate(firsts):
        last = firsts[i + 1] if i + 1 < len(firsts) else len(beats)
        end = beats[last] if last < len(beats) else duration
        bars.append(Bar(i + 1, beats[first], end, first, last - first))
    counts = [b.beats for b in bars[:-1]] or [4]
    meter = int(np.bincount(counts).argmax())
    return Grid(
        bpm=float(timeline.get("bpm") or 0),
        beats=beats,
        bars=bars,
        meter=meter,
        pickup_beats=firsts[0] if firsts else 0,
        irregular=[b.number for b in bars[:-1] if b.beats != meter],
    )


def bar_means(values: np.ndarray, g: Grid) -> np.ndarray:
    """Average per-beat values (last axis) over each bar."""
    values = np.asarray(values, dtype=np.float64)
    out = []
    for bar in g.bars:
        chunk = values[..., bar.first_beat : bar.first_beat + max(1, bar.beats)]
        out.append(
            chunk.mean(axis=-1) if chunk.shape[-1] else np.zeros(values.shape[:-1])
        )
    return np.stack(out, axis=-1)


def percentile_rank(values: np.ndarray, value: float) -> float:
    return float((np.asarray(values) <= value).mean())


def word(kind: str, rank: float) -> str:
    words = LABEL_WORDS[kind]
    return words[min(len(words) - 1, int(rank * len(words)))]


def key_of(chroma: np.ndarray) -> tuple[str, float]:
    """Best Krumhansl key for a chroma profile, and how far it beats the
    runner-up (0-1, larger is surer)."""
    profile = np.asarray(chroma, dtype=np.float64)
    if profile.sum() <= 0:
        return "unknown", 0.0
    scores = []
    for tonic in range(12):
        for name, template in (("major", MAJOR), ("minor", MINOR)):
            r = np.corrcoef(profile, np.roll(template, tonic))[0, 1]
            scores.append((r, f"{PITCHES[tonic]} {name}"))
    scores.sort(reverse=True)
    return scores[0][1], float(max(0.0, scores[0][0] - scores[1][0]))


@dataclass
class Section:
    id: str
    label: str
    first_bar: int
    last_bar: int
    start: float
    end: float
    words: dict[str, str] = field(default_factory=dict)
    ranks: dict[str, float] = field(default_factory=dict)
    stems: dict[str, str] = field(default_factory=dict)
    vocal_register: str = ""
    group: str = ""
    changes: list[str] = field(default_factory=list)
    key: str = ""


def sections(
    timeline: dict[str, Any], g: Grid, f: dict[str, np.ndarray]
) -> list[Section]:
    """Sections on whole bars, described against the song, with repetition
    groups (A1, A2', B1 ...) and what changed since the group's first."""
    rows = [s for s in timeline["sections"] if s["label"] not in ("start", "end")]
    bars_rms = bar_means(f["mix_rms_db"], g)
    bars_density = bar_means(f["mix_onsets_per_beat"], g)
    bars_bright = bar_means(f["mix_centroid_hz"], g)
    bars_width = bar_means(f["mix_width"], g)
    stem_bars = {s: bar_means(f[f"{s}_rms_db"], g) for s in STEMS}
    stem_loud = {s: float(np.percentile(stem_bars[s], 90)) for s in STEMS}
    f0 = np.asarray(f["vocals_f0_hz"], dtype=np.float64)
    voiced = f0[f0 > 0]
    chroma = bar_means(f["chroma"], g)
    mfcc = bar_means(f["mfcc"], g)
    found: list[Section] = []
    for s in rows:
        first = g.bar_at(float(s["start"])).number
        last = max(
            first, g.bar_at(max(float(s["start"]), float(s["end"]) - 0.1)).number
        )
        if found and first <= found[-1].last_bar:
            if first == found[-1].first_bar:
                continue
            found[-1].last_bar = first - 1
        span = slice(first - 1, last)
        section = Section(
            id=f"S{len(found) + 1}",
            label=s["label"],
            first_bar=first,
            last_bar=last,
            start=g.bars[first - 1].start,
            end=g.bars[last - 1].end,
        )
        for kind, values in (
            ("energy", bars_rms),
            ("density", bars_density),
            ("brightness", bars_bright),
            ("width", bars_width),
        ):
            rank = percentile_rank(values, float(values[span].mean()))
            section.ranks[kind] = round(rank, 2)
            section.words[kind] = word(kind, rank)
        levels = {st: float(stem_bars[st][span].mean()) for st in STEMS}
        lead = max(
            levels,
            key=lambda st: levels[st] - stem_loud[st] + (6 if st == "vocals" else 0),
        )
        for st in STEMS:
            gap = stem_loud[st] - levels[st]
            section.stems[st] = (
                "absent"
                if gap > PRESENT_DB
                else "full"
                if gap <= LEAD_DB
                else "present"
            )
        if section.stems[lead] != "absent":
            section.stems[lead] = "lead"
        beats = slice(
            g.bars[first - 1].first_beat,
            g.bars[last - 1].first_beat + g.bars[last - 1].beats,
        )
        sung = f0[beats][f0[beats] > 0]
        if sung.size >= 4 and voiced.size:
            rank = percentile_rank(voiced, float(np.median(sung)))
            section.vocal_register = ("low", "middle", "high")[min(2, int(rank * 3))]
        section.key, _ = key_of(chroma[:, span].mean(axis=1))
        found.append(section)
    _group(found, chroma, mfcc, stem_bars)
    return found


def _similarity(a: Section, b: Section, chroma: np.ndarray, mfcc: np.ndarray) -> float:
    """Bar-by-bar cosine of harmony and timbre over the shorter section."""
    n = min(a.last_bar - a.first_bar, b.last_bar - b.first_bar) + 1
    if n < 2:
        return 0.0

    def unit(m: np.ndarray) -> np.ndarray:
        m = m - m.mean(axis=0, keepdims=True)
        return m / (np.linalg.norm(m, axis=0, keepdims=True) + 1e-9)

    x = slice(a.first_bar - 1, a.first_bar - 1 + n)
    y = slice(b.first_bar - 1, b.first_bar - 1 + n)
    harmony = float((unit(chroma[:, x]) * unit(chroma[:, y])).sum(axis=0).mean())
    timbre_a, timbre_b = mfcc[1:, x], mfcc[1:, y]
    timbre = float(
        (timbre_a * timbre_b).sum(axis=0).mean()
        / (
            np.linalg.norm(timbre_a, axis=0).mean()
            * np.linalg.norm(timbre_b, axis=0).mean()
            + 1e-9
        )
    )
    return 0.7 * harmony + 0.3 * timbre


def _group(
    found: list[Section], chroma: np.ndarray, mfcc: np.ndarray, stem_bars: dict
) -> None:
    letters: list[tuple[str, Section]] = []
    counts: dict[str, int] = {}
    for section in found:
        best, score = None, REPEAT_SIMILARITY
        for letter, first in letters:
            s = _similarity(first, section, chroma, mfcc)
            if s >= score:
                best, score = (letter, first), s
        if best is None:
            letter = chr(ord("A") + len(letters)) if len(letters) < 26 else "Z"
            letters.append((letter, section))
            counts[letter] = 1
            section.group = f"{letter}1"
            continue
        letter, first = best
        counts[letter] += 1
        section.changes = _changes(first, section, stem_bars)
        section.group = f"{letter}{counts[letter]}" + ("'" if section.changes else "")


def _changes(first: Section, later: Section, stem_bars: dict) -> list[str]:
    """What a return does differently from the group's first appearance."""
    notes = []
    for st in STEMS:
        if first.stems[st] != later.stems[st]:
            notes.append(f"{st} {first.stems[st]} -> {later.stems[st]}")
        else:
            a = stem_bars[st][first.first_bar - 1 : first.last_bar].mean()
            b = stem_bars[st][later.first_bar - 1 : later.last_bar].mean()
            if abs(b - a) >= 4 and later.stems[st] != "absent":
                notes.append(f"{st} {'+' if b > a else ''}{b - a:.0f} dB")
    for kind in ("energy", "density", "brightness", "width"):
        if first.words[kind] != later.words[kind]:
            notes.append(f"{kind} {first.words[kind]} -> {later.words[kind]}")
    length = (later.last_bar - later.first_bar) - (first.last_bar - first.first_bar)
    if length:
        notes.append(f"{'+' if length > 0 else ''}{length} bars")
    if (
        first.vocal_register
        and later.vocal_register
        and first.vocal_register != later.vocal_register
    ):
        notes.append(f"vocals {first.vocal_register} -> {later.vocal_register}")
    return notes


@dataclass
class Moment:
    time: float
    kind: str
    detail: str
    salience: float


def moments(
    timeline: dict[str, Any], g: Grid, f: dict[str, np.ndarray], found: list[Section]
) -> list[Moment]:
    """Points a light should consider, most salient first: drops, stops,
    surges and falls, stems entering or leaving, section changes."""
    events: list[Moment] = []
    for d in timeline.get("drops") or []:
        if d["strength"] >= 0.2:
            events.append(
                Moment(
                    float(d["time"]),
                    "drop",
                    f"strength {d['strength']:.2f}",
                    0.6 + 0.4 * d["strength"],
                )
            )
    beats = np.asarray(g.beats)
    rms = np.asarray(f["mix_rms_db"], dtype=np.float64)
    # Not inside the quietest quarter of the song (intros, outros fading out).
    loud_floor = np.percentile(rms, 25)
    window = max(4, 2 * g.meter)
    for i in range(window, len(rms) - 1):
        before = rms[i - window : i].mean()
        if (
            before >= loud_floor
            and rms[i] < before - STOP_DB
            and rms[i + 1 : i + 4].max(initial=-99) > before - 6
        ) and (not events or abs(events[-1].time - beats[i]) > 1):
            events.append(
                Moment(
                    float(beats[i]),
                    "stop",
                    f"mix drops {before - rms[i]:.0f} dB for a beat",
                    min(1.0, 0.5 + (before - rms[i]) / 40),
                )
            )
    bars_rms = bar_means(rms, g)
    span = 4
    for b in range(span, len(bars_rms) - span + 1):
        delta = bars_rms[b : b + span].mean() - bars_rms[b - span : b].mean()
        if abs(delta) >= SURGE_DB:
            prev = (
                events[-1] if events and events[-1].kind in ("surge", "fall") else None
            )
            if (
                prev
                and abs(prev.time - g.bars[b].start) < 4 * 60 / max(g.bpm, 1) * g.meter
            ):
                continue
            events.append(
                Moment(
                    g.bars[b].start,
                    "surge" if delta > 0 else "fall",
                    f"{delta:+.0f} dB over 4 bars",
                    min(1.0, 0.3 + abs(delta) / 15),
                )
            )
    stem_bars = {s: bar_means(f[f"{s}_rms_db"], g) for s in STEMS}
    for st in STEMS:
        loud = np.percentile(stem_bars[st], 90)
        on = stem_bars[st] > loud - PRESENT_DB
        for b in range(1, len(on)):
            if on[b] != on[b - 1] and (b + 1 >= len(on) or on[b + 1] == on[b]):
                events.append(
                    Moment(
                        g.bars[b].start,
                        f"{st} {'in' if on[b] else 'out'}",
                        "",
                        0.45 if st in ("drums", "vocals") else 0.35,
                    )
                )
    for prev, section in itertools.pairwise(found):
        same = prev.group.rstrip("'")[0] == section.group.rstrip("'")[0]
        events.append(
            Moment(
                section.start,
                "section",
                f"{prev.id} {prev.label} -> {section.id} {section.label} ({section.group})",
                0.3 if same else 0.5,
            )
        )
    events.sort(key=lambda m: (-m.salience, m.time))
    return events


def lyric_lines(
    lyrics: dict[str, Any] | None, g: Grid, found: list[Section]
) -> dict[str, list[tuple[str, str]]]:
    """Synced lyric lines per section id as (bar.beat, line)."""
    by_section: dict[str, list[tuple[str, str]]] = {s.id: [] for s in found}
    for row in (lyrics or {}).get("synced", []):
        if not row["line"]:
            continue
        owner = next(
            (s for s in reversed(found) if s.start <= row["t"] + 0.3),
            found[0] if found else None,
        )
        if owner:
            by_section[owner.id].append((g.address(row["t"]), row["line"]))
    return by_section


def arc(g: Grid, f: dict[str, np.ndarray], bars_per_cell: int = 4) -> str:
    """Mix loudness per 4 bars as digits 0-9 against the song's range."""
    rms = bar_means(f["mix_rms_db"], g)
    lo, hi = np.percentile(rms, 5), np.percentile(rms, 98)
    cells = [
        rms[i : i + bars_per_cell].mean() for i in range(0, len(rms), bars_per_cell)
    ]
    return "".join(
        str(int(np.clip((c - lo) / max(hi - lo, 1e-6) * 9.99, 0, 9))) for c in cells
    )
