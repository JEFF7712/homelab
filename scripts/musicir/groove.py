"""Each section's drum groove, and where it breaks.

The service's drum onsets miss hits and invent others (a synth stab leaking
into the kick stem, a band-split snare firing all over the bar). A groove is
steadier: each part's recurring positions in the section's bars, on the
sixteenth-note grid instructions.rhythm uses. From it come

    kick_groove, snare_groove, hat_groove, ride_groove
        the part's hits that fit its groove, snapped to the grid slot
    kick_missing, snare_missing
        a groove slot the part skipped while still playing (strength: how
        regularly the section hits that slot). Not when a hit of the part
        lands within a sixteenth of the slot (a late or leaky hit is
        uncertain, not a skip), nor when the part's pattern fills more than
        half the bar (bleed or a roll, not a groove to skip from).
    fill
        three or more off-groove snare or tom hits within any one beat's span;
        toms that recur on the grid (a drum machine's) are a groove, and hits
        landing with a kick (a stab leaking into every drum stem) are not fills
    drum_break
        a beat where the groove expects hits and no drum plays at all

Pure numpy over event lists: tests run it on synthetic streams.
"""

from __future__ import annotations

from typing import Any

from scripts.musicir import instruments, layers

# A hit belongs to a slot within this many seconds, at most this share of a
# sixteenth: wide enough for a late detector, narrow enough to keep fills apart.
SNAP_SECONDS = 0.1
SNAP_SHARE = 0.45
GROOVE_PARTS = ("kick", "snare", "hat", "ride")
MISSING_PARTS = ("kick", "snare")
FILL_PARTS = ("snare", "tom")
DRUM_PARTS = ("kick", "snare", "hat", "tom", "ride", "crash")
FILL_HITS = 3
# A fill hit this close to a kick is one sound leaking into both stems.
SAME_HIT = 0.03
# A skip counts only at slots at least this share of the section's bars hit.
MISSING_SHARE = 0.75


def slot_times(bar: layers.Bar, slots: int) -> list[float]:
    length = bar.end - bar.start
    return [bar.start + length * s / slots for s in range(slots)]


def snap(bar: layers.Bar, slots: int) -> float:
    return min(SNAP_SECONDS, SNAP_SHARE * (bar.end - bar.start) / slots)


def nearest(times: list[float], at: float, within: float) -> int | None:
    best = None
    for i, t in enumerate(times):
        if abs(t - at) <= within and (
            best is None or abs(t - at) < abs(times[best] - at)
        ):
            best = i
    return best


def streams(
    sections: list[layers.Section], g: layers.Grid, events: dict[str, Any]
) -> dict[str, list[list[float]]]:
    slots = g.meter * 4
    out: dict[str, list[list[float]]] = {
        **{f"{p}_groove": [] for p in GROOVE_PARTS},
        **{f"{p}_missing": [] for p in MISSING_PARTS},
        "fill": [],
        "drum_break": [],
    }
    hits = {p: [(float(t), float(s)) for t, s in events.get(p, [])] for p in DRUM_PARTS}
    for section in sections:
        bars = g.bars[section.first_bar - 1 : section.last_bar]
        if len(bars) < 2:
            continue
        # A hit just early for the section's first downbeat belongs to it.
        inside = {
            p: [
                h
                for h in hits[p]
                if section.start - SNAP_SECONDS <= h[0] < section.end - SNAP_SECONDS
            ]
            for p in DRUM_PARTS
        }
        grooves = {
            p: instruments.pattern([t for t, _ in inside[p]], bars, g.meter)
            for p in (*GROOVE_PARTS, "tom")
        }
        shares = {
            p: instruments.slot_shares([t for t, _ in inside[p]], bars, g.meter)
            for p in GROOVE_PARTS
        }
        off: dict[str, list[float]] = {p: [] for p in FILL_PARTS}
        for p in FILL_PARTS:
            groove = grooves.get(p, set())
            for t, _ in inside[p]:
                bar = g.bar_at(t)
                width = snap(bar, slots)
                at = slot_times(bar, slots)
                # A hit just before the next downbeat belongs to its slot 0.
                fits = any(abs(t - at[s]) <= width for s in groove) or (
                    0 in groove and abs(t - bar.end) <= width
                )
                if not fits:
                    off[p].append(t)
        for p in GROOVE_PARTS:
            groove = grooves[p]
            if not groove:
                continue
            times = [t for t, _ in inside[p]]
            steady = len(groove) <= slots // 2
            played_last = False
            for bar in bars:
                width = snap(bar, slots)
                sixteenth = (bar.end - bar.start) / slots
                at = slot_times(bar, slots)
                played = False
                for s in sorted(groove):
                    k = nearest(times, at[s], width)
                    if k is not None:
                        out[f"{p}_groove"].append([round(at[s], 3), inside[p][k][1]])
                        played = True
                for s in sorted(groove):
                    if (
                        p in MISSING_PARTS
                        and steady
                        and (played or played_last)
                        and shares[p][s] >= MISSING_SHARE
                        and nearest(times, at[s], sixteenth) is None
                    ):
                        out[f"{p}_missing"].append(
                            [round(at[s], 3), round(float(shares[p][s]), 2)]
                        )
                played_last = played
        # Fills and breaks, beat by beat.
        expected = {s for p in GROOVE_PARTS for s in grooves[p]}
        every = sorted(t for p in DRUM_PARTS for t, _ in inside[p])
        kicks = [t for t, _ in inside["kick"]]
        fill_hits = sorted(
            t
            for p in FILL_PARTS
            for t in off[p]
            if not any(abs(t - k) <= SAME_HIT for k in kicks)
        )
        # A run of fill hits within one beat's span, wherever it starts.
        i = 0
        while i < len(fill_hits):
            bar = g.bar_at(fill_hits[i])
            span = (bar.end - bar.start) / g.meter
            j = i
            while j + 1 < len(fill_hits) and fill_hits[j + 1] < fill_hits[i] + span:
                j += 1
            if j - i + 1 >= FILL_HITS:
                out["fill"].append([round(fill_hits[i], 3), min(1.0, (j - i + 1) / 4)])
                i = j + 1
            else:
                i += 1
        sounded_before = False
        for bar in bars:
            length = (bar.end - bar.start) / g.meter
            for beat in range(g.meter):
                start = bar.start + beat * length
                end = start + length
                wanted = any(beat * 4 <= s < beat * 4 + 4 for s in expected)
                sounded = any(start - 0.05 <= t < end - 0.05 for t in every)
                if wanted and not sounded and sounded_before:
                    out["drum_break"].append([round(start, 3), 1.0])
                sounded_before = sounded
    for rows in out.values():
        rows.sort()
    return out


def deviations(found: dict[str, list[list[float]]]) -> list[tuple[float, str]]:
    """The breaks a director should know about, in time order."""
    rows = [(t, "drum break") for t, _ in found.get("drum_break", [])]
    rows += [(t, "fill") for t, _ in found.get("fill", [])]
    for part in MISSING_PARTS:
        rows += [(t, f"{part} skipped") for t, _ in found.get(f"{part}_missing", [])]
    return sorted(rows)
