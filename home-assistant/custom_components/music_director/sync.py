"""Where in the song we are: LedFx's live loudness against the timeline.

The song-timeline service stores each song's onset envelope (how sharply
loudness rises, ENVELOPE_FPS frames a second). The director keeps the last
seconds of LedFx's melbank level; turned into onsets the same way, the
window slides along the envelope and the best normalised correlation gives
the song time of the window's start. Onsets, not levels, because LedFx
applies its own gain control. Pure logic: the caller supplies the clock.
"""

from __future__ import annotations

import base64
import math
from collections.abc import Sequence
from dataclasses import dataclass

ENVELOPE_FPS = 50
# Live audio needed before an alignment is tried, and the most used.
MIN_WINDOW_SECONDS = 10.0
MAX_WINDOW_SECONDS = 16.0
# Search this far either side of the expected position first.
NEAR_SECONDS = 8.0
# A match must correlate at least this well, and beat the best match more
# than PEAK_EXCLUSION_SECONDS away by MIN_MARGIN, to be trusted.
MIN_CONFIDENCE = 0.35
MIN_MARGIN = 0.08
PEAK_EXCLUSION_SECONDS = 0.5


@dataclass(frozen=True)
class Alignment:
    # Song time (seconds) of the live window's first frame.
    song_time: float
    confidence: float


def decode(encoded: str) -> list[float]:
    return [float(b) for b in base64.b64decode(encoded)]


def live_onsets(
    samples: Sequence[tuple[float, float]], start: float, end: float
) -> list[float]:
    """Onsets at ENVELOPE_FPS from (time, level) samples in [start, end):
    the loudest level per frame (frames without samples repeat the last),
    then the half-wave rectified change in log level."""
    count = int((end - start) * ENVELOPE_FPS)
    if count <= 1:
        return []
    frames: list[float | None] = [None] * count
    for moment, level in samples:
        index = int((moment - start) * ENVELOPE_FPS)
        if 0 <= index < count:
            current = frames[index]
            frames[index] = level if current is None else max(current, level)
    levels: list[float] = []
    last = 0.0
    for value in frames:
        last = last if value is None else value
        levels.append(math.log1p(max(0.0, last)))
    return [0.0] + [max(0.0, b - a) for a, b in zip(levels, levels[1:])]


def _normalised(values: Sequence[float]) -> tuple[list[float], float]:
    mean = sum(values) / len(values)
    centred = [v - mean for v in values]
    return centred, math.sqrt(sum(v * v for v in centred))


def _scores(
    envelope: Sequence[float], live: Sequence[float], lags: range
) -> list[tuple[int, float]]:
    window, window_norm = _normalised(live)
    if window_norm == 0:
        return []
    size = len(live)
    scores = []
    for lag in lags:
        segment = envelope[lag : lag + size]
        if len(segment) < size:
            continue
        centred, norm = _normalised(segment)
        if norm == 0:
            continue
        dot = sum(a * b for a, b in zip(centred, window))
        scores.append((lag, dot / (norm * window_norm)))
    return scores


def _best(scores: list[tuple[int, float]]) -> Alignment | None:
    if not scores:
        return None
    lag, best = max(scores, key=lambda item: item[1])
    exclusion = PEAK_EXCLUSION_SECONDS * ENVELOPE_FPS
    rival = max(
        (score for other, score in scores if abs(other - lag) > exclusion),
        default=0.0,
    )
    if best < MIN_CONFIDENCE or best - rival < MIN_MARGIN:
        return None
    return Alignment(lag / ENVELOPE_FPS, round(best, 3))


def align(
    envelope: Sequence[float], live: Sequence[float], expected: float
) -> Alignment | None:
    """The song time of live[0]: first within NEAR_SECONDS of expected (the
    song time the caller believes live[0] is at), then anywhere in the song
    (a resumed or skipped-into song). None when nothing matches clearly."""
    if (
        not MIN_WINDOW_SECONDS * ENVELOPE_FPS
        <= len(live)
        <= (MAX_WINDOW_SECONDS * ENVELOPE_FPS)
    ):
        return None
    centre = round(expected * ENVELOPE_FPS)
    reach = round(NEAR_SECONDS * ENVELOPE_FPS)
    near = range(max(0, centre - reach), max(0, centre + reach + 1))
    found = _best(_scores(envelope, live, near))
    if found is not None:
        return found
    return _best(
        _scores(envelope, live, range(0, max(0, len(envelope) - len(live)) + 1))
    )
