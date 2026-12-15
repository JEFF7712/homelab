"""Who plays what in each section, from the song-timeline service's event
streams (version 2: six-stem onsets, transcribed notes, pitch signals), so a
director can tell which instrument carries a part:

    kick 1 and 3 · snare 2 and 4 · hats 8ths · bass 1, 2&, E1-B1 ·
    guitar 16ths, A3-E4 · other instruments sustained · vocals 80%, C4-G4

Rhythm is where a part's onsets fall in the bar, on a sixteenth-note grid:
a position counts when at least PATTERN_SHARE of the section's bars hit it.
Pure numpy: tests run it on synthetic streams.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

import numpy as np

from scripts.musicir import layers

PATTERN_SHARE = 0.5
# A part plays in a section with this many onsets a bar, or (pitched parts)
# sounding this share of the section. Crashes are rarer than that: a section
# lists them by count (CRASH_PARTS).
MIN_PER_BAR = 0.5
MIN_SOUNDING = 0.3
CRASH_PARTS = ("crash",)
# Sustained: sounding most of the time with at most this many onsets a beat.
SUSTAIN_SOUNDING = 0.6
SUSTAIN_PER_BEAT = 1.0
PITCH_RANGE = (24.0, 96.0)  # services/song-timeline/eventstreams.py


@dataclass(frozen=True)
class Part:
    label: str
    onsets: str
    pitch: str | None = None


PARTS = (
    Part("kick", "kick"),
    Part("snare", "snare"),
    Part("hats", "hat"),
    Part("toms", "tom"),
    Part("ride", "ride"),
    Part("crash", "crash"),
    Part("bass", "bass_note", "bass.pitch"),
    Part("guitar", "guitar", "guitar.pitch"),
    Part("piano", "piano", "piano.pitch"),
    Part("other instruments", "remainder"),
    Part("vocals", "phrase", "vocals.pitch"),
)


def decode(signals: dict[str, Any], name: str) -> np.ndarray | None:
    value = signals.get(name)
    if not isinstance(value, str):
        return None
    return np.frombuffer(base64.b64decode(value), dtype=np.uint8)


def midi(values: np.ndarray) -> np.ndarray:
    """Pitch signal (1-255, 0 silent) to MIDI for its sounding frames."""
    low, high = PITCH_RANGE
    sounding = values[values > 0].astype(np.float64)
    return low + (sounding - 1) / 254 * (high - low)


def note_name(number: float) -> str:
    n = round(number)
    return f"{layers.PITCHES[n % 12]}{n // 12 - 1}"


def slot_name(slot: int) -> str:
    return f"{slot // 4 + 1}{('', 'e', '&', 'a')[slot % 4]}"


def slot_shares(times: list[float], bars: list[layers.Bar], meter: int) -> np.ndarray:
    """The share of the bars with an onset at each sixteenth of the bar."""
    slots = meter * 4
    hits = np.zeros(slots)
    for bar in bars:
        length = bar.end - bar.start
        if length <= 0:
            continue
        inside = {
            round((t - bar.start) / length * slots) % slots
            for t in times
            if bar.start - length / (2 * slots) <= t < bar.end - length / (2 * slots)
        }
        for slot in inside:
            hits[slot] += 1
    return hits / max(1, len(bars))


def pattern(times: list[float], bars: list[layers.Bar], meter: int) -> set[int]:
    """The sixteenths at least PATTERN_SHARE of the bars hit."""
    shares = slot_shares(times, bars, meter)
    return {int(s) for s in np.flatnonzero(shares >= PATTERN_SHARE)}


def rhythm(times: list[float], bars: list[layers.Bar], meter: int) -> str:
    """Where onsets fall in the bar: named shapes, else the positions."""
    slots = meter * 4
    pattern_slots = pattern(times, bars, meter)
    beats = set(range(0, slots, 4))
    eighths = set(range(0, slots, 2))
    if not pattern_slots:
        return "loose"
    if len(pattern_slots) >= slots * 3 // 4:
        return "16ths"
    if pattern_slots == eighths:
        return "8ths"
    if pattern_slots == beats:
        return "every beat"
    if meter == 4 and pattern_slots == {0, 8}:
        return "1 and 3"
    if meter == 4 and pattern_slots == {4, 12}:
        return "2 and 4"
    if len(pattern_slots) > 6:
        return f"{len(pattern_slots)} of {slots} sixteenths"
    return ", ".join(slot_name(s) for s in sorted(pattern_slots))


def describe(
    section: layers.Section, g: layers.Grid, service: dict[str, Any]
) -> list[str]:
    """One phrase per part playing in the section."""
    events = service.get("events", {})
    signals = service.get("signals", {})
    fps = float(signals.get("fps") or 100)
    bars = g.bars[section.first_bar - 1 : section.last_bar]
    if not bars:
        return []
    beats = sum(b.beats for b in bars) or 1
    a, b = int(section.start * fps), int(section.end * fps)
    out = []
    for part in PARTS:
        times = [
            t
            for t, _ in events.get(part.onsets, [])
            if section.start <= t < section.end
        ]
        signal = decode(signals, part.pitch) if part.pitch else None
        window = signal[a:b] if signal is not None else np.zeros(0, dtype=np.uint8)
        sounding = float((window > 0).mean()) if window.size else 0.0
        per_bar = len(times) / len(bars)
        if part.label in CRASH_PARTS:
            if times:
                out.append(f"{part.label} x{len(times)}")
            continue
        if per_bar < MIN_PER_BAR and sounding < MIN_SOUNDING:
            continue
        if part.label == "vocals":
            words = [f"{sounding:.0%} sung"]
        elif sounding >= SUSTAIN_SOUNDING and len(times) / beats <= SUSTAIN_PER_BEAT:
            words = ["sustained"]
        else:
            words = [rhythm(times, bars, g.meter)]
        if window.size and sounding >= 0.05:
            notes = midi(window)
            low, high = np.percentile(notes, [5, 95])
            words.append(
                note_name(low)
                if round(low) == round(high)
                else f"{note_name(low)}-{note_name(high)}"
            )
        out.append(f"{part.label} {', '.join(words)}")
    return out
