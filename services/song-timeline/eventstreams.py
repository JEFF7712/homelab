"""Event streams and dense signals for Music Studio's effect language
(gitops/websites/music-studio/fx-*.js: since(name), until(name),
count(name), strength(name)), beside each song's timeline.

    {"version": 3, "duration": s,
     "separation": {"six": "htdemucs_6s" | "bs_roformer_sw",
                    "drums": "mdx23c_drumsep"},
     "events": {name: [[seconds, strength 0-1], ...]},
     "signals": {"fps": 100, name: "<base64 uint8>"}}

Event names: kick, snare, hat, tom, ride, crash (onsets of the drums stem
split by DrumSep; drum_hits' band labels where it is unavailable), bass, vocal,
other (onsets of the four-stem separation; other is everything but drums,
bass and vocals), guitar, piano, remainder (onsets of the six-stem
separation; remainder is what is left after guitar and piano, such as
strings, synths and pads), bass_note, guitar_note, piano_note, other_note
(transcribed note starts), hit (strong full-mix onsets), phrase,
phrase_end (sung phrases), bar, section, drop, build, stop, surge
(structure). Times are seconds, sorted, with points of one name closer than
MERGE_SECONDS joined; no text. Lyric lines are not here: the service has no
lyrics. Version 2 added the six-stem and note streams and moved
vocals.pitch to the shared PITCH_RANGE; version 3 split the drums (DrumSep)
and records the separations used: the rich tier's six stems come from
BS-RoFormer SW instead of htdemucs_6s.

Pure numpy: analyzer.py supplies the envelopes from the demucs stems, so
these rules run in tests without audio or a GPU.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np

EVENTS_VERSION = 3
BASE_SIX = "htdemucs_6s"
RICH_SIX = "bs_roformer_sw"
DRUMS = "mdx23c_drumsep"
# DrumSep's stems and the event names they publish.
DRUM_PIECES = {
    "kick": "kick",
    "snare": "snare",
    "toms": "tom",
    "hh": "hat",
    "ride": "ride",
    "crash": "crash",
}
MERGE_SECONDS = 0.03
NAME = re.compile(r"^[a-z][a-z0-9_]*$")
# Drum onsets: a local maximum of the drums stem's onset envelope (within
# PEAK_SECONDS) at least ONSET_MIN of its 95th percentile and LOCAL_RISE
# times its mean over the surrounding LOCAL_SECONDS, HIT_GAP apart.
PEAK_SECONDS = 0.03
ONSET_MIN = 0.25
LOCAL_SECONDS = 0.5
LOCAL_RISE = 1.3
HIT_GAP = 0.05
# Each onset is a kick, snare and/or hat when that band's flux, just after
# it, reaches BAND_MIN of the band's typical hit (95th percentile over the
# onsets); a snare also needs its band to rise more than the kick band
# (kick harmonics reach it). On the 2026-12 research corpus this put
# snares on the backbeat in seven of thirteen songs.
BAND_MIN = 0.4
SNARE_OVER_KICK = 0.8
# Drops below this strength get no event (song-timeline marks a 1.8x jump
# in drums and bass as strength 0; Music Mode's choreo uses the same floor).
DROP_STRENGTH = 0.2
# A stop: the mix this far below the beats before it for a beat, coming
# back; at most one a second and not inside the quietest quarter of the
# song. A surge or fall: the mix this far up or down over four bars.
STOP_DB = 14.0
SURGE_DB = 5.0


def merge(points: list[list[float]]) -> list[list[float]]:
    """Sorted [time, strength] with points closer than MERGE_SECONDS joined
    (the stronger strength kept)."""
    out: list[list[float]] = []
    for time, strength in sorted(points):
        if out and time - out[-1][0] < MERGE_SECONDS:
            out[-1][1] = max(out[-1][1], round(float(strength), 2))
        else:
            out.append([round(float(time), 3), round(float(strength), 2)])
    return out


def local_maxima(envelope: np.ndarray, fps: float) -> np.ndarray:
    """Frames of an onset envelope's peaks (see the constants above)."""
    envelope = np.asarray(envelope, dtype=np.float64)
    if envelope.size == 0:
        return np.array([], dtype=int)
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


def stem_hits(envelope: np.ndarray, mask: np.ndarray, fps: float) -> list[list[float]]:
    """[seconds, strength] at a separated stem's onset peaks (local_maxima)
    in its audible frames; strength against its 95th percentile."""
    envelope = np.asarray(envelope, dtype=np.float64)
    scale = (float(np.percentile(envelope, 95)) if envelope.size else 0.0) or 1.0
    return [
        [round(float(f) / fps, 3), round(min(1.0, float(envelope[f]) / scale), 2)]
        for f in local_maxima(envelope, fps)
        if mask.size and mask[min(len(mask) - 1, int(f))]
    ]


def drum_hits(
    onset: np.ndarray, bands: dict[str, np.ndarray], fps: float
) -> dict[str, list[list[float]]]:
    """Kick, snare and hat hits from the drums stem's onset envelope and the
    spectral flux of its kick, snare and hat bands (one value per frame)."""
    frames = local_maxima(onset, fps)
    at = {
        k: np.array(
            [
                np.asarray(v, dtype=np.float64)[max(0, f - 1) : f + 3].max()
                for f in frames
            ]
        )
        for k, v in bands.items()
    }
    scale = {
        k: (float(np.percentile(v, 95)) if v.size else 0.0) or 1.0
        for k, v in at.items()
    }
    found: dict[str, list[list[float]]] = {"kick": [], "snare": [], "hat": []}
    for i, frame in enumerate(frames):
        rise = {k: float(at[k][i]) / scale[k] for k in ("kick", "snare", "hat")}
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


# Sung phrases: a frame is sung when the vocal stem is within PHRASE_DB of
# its own loud level and audible (below).
# Gaps shorter than PHRASE_GAP join; phrases shorter than PHRASE_MIN drop.
PHRASE_DB = 20.0
PHRASE_GAP = 0.35
PHRASE_MIN = 0.4


# A stem is audible where it is no more than UNDER_MIX_DB under the mix and
# above FLOOR_DB (dBFS). Separation bleed (a guitar stem in a song with no
# guitar, a vocal stem in an instrumental) is loud only against itself;
# onsets, notes and phrases outside audible frames are dropped.
UNDER_MIX_DB = 25.0
FLOOR_DB = -50.0
# Transcribed notes (basic-pitch: start, end, MIDI pitch, amplitude 0-1)
# quieter than NOTE_MIN drop. A stem audible for less than TRANSCRIBE_MIN of
# the song is not transcribed at all. Pitch signals map MIDI PITCH_RANGE to
# 1-255 and are 0 where nothing sounds; bass follows its lowest note, other
# stems their highest (the line a listener follows).
NOTE_MIN = 0.25
TRANSCRIBE_MIN = 0.02
PITCH_RANGE = (24.0, 96.0)

Note = tuple[float, float, int, float]


def audible(stem_db: np.ndarray, mix_db: np.ndarray) -> np.ndarray:
    """Per frame: the stem is really playing, not bleeding (see FLOOR_DB)."""
    level = np.asarray(stem_db, dtype=np.float64)
    mix = np.asarray(mix_db, dtype=np.float64)
    n = min(len(level), len(mix))
    return (level[:n] > mix[:n] - UNDER_MIX_DB) & (level[:n] > FLOOR_DB)


def _heard(time: float, mask: np.ndarray, fps: float) -> bool:
    return bool(mask.size) and bool(mask[min(len(mask) - 1, int(time * fps))])


def heard(points: list[list[float]], mask: np.ndarray, fps: float) -> list[list[float]]:
    """The points (onsets) that fall in audible frames."""
    return [p for p in points if _heard(p[0], mask, fps)]


def heard_notes(notes: list[Note], mask: np.ndarray, fps: float) -> list[Note]:
    """Notes loud enough (NOTE_MIN) that start in audible frames."""
    return [n for n in notes if n[3] >= NOTE_MIN and _heard(n[0], mask, fps)]


def note_starts(notes: list[Note]) -> list[list[float]]:
    """[start, amplitude] per note; a chord's notes merge into one event."""
    return [[n[0], min(1.0, n[3])] for n in notes]


def pitch_scale(midi: np.ndarray) -> np.ndarray:
    """MIDI (NaN where silent) to 1-255 over PITCH_RANGE, 0 where silent."""
    low, high = PITCH_RANGE
    return np.where(
        np.isfinite(midi), 1 + (np.clip(midi, low, high) - low) / (high - low) * 254, 0
    )


def pitch_track(
    notes: list[Note], duration: float, fps: float, lowest: bool
) -> np.ndarray:
    """The sounding line per frame (lowest note for bass, else highest),
    scaled by pitch_scale."""
    frames = int(duration * fps)
    line = np.full(frames, np.nan)
    for start, end, pitch, _ in notes:
        a = max(0, int(start * fps))
        b = min(frames, max(a + 1, int(end * fps)))
        held = line[a:b]
        better = np.isnan(held) | ((pitch < held) if lowest else (pitch > held))
        held[better] = pitch
    return pitch_scale(line)


def phrases(
    vocal_db: np.ndarray, mix_db: np.ndarray, fps: float
) -> tuple[list[list[float]], list[list[float]]]:
    """Phrase starts and ends as [seconds, strength], the strength being the
    phrase's loudness against the vocals' loud level (0-1)."""
    level = np.asarray(vocal_db, dtype=np.float64)
    mix = np.asarray(mix_db, dtype=np.float64)[: len(level)]
    level = level[: len(mix)]
    if level.size == 0:
        return [], []
    sung = (level > np.percentile(level, 90) - PHRASE_DB) & audible(level, mix)
    spans: list[list[float]] = []
    start = None
    for i, on in enumerate(sung):
        t = i / fps
        if on and start is None:
            start = t
        elif not on and start is not None:
            spans.append([start, t])
            start = None
    if start is not None:
        # Still singing at the last frame: the phrase ends with the song.
        spans.append([start, len(sung) / fps])
    joined: list[list[float]] = []
    for a, b in spans:
        if joined and a - joined[-1][1] < PHRASE_GAP:
            joined[-1][1] = b
        else:
            joined.append([a, b])
    peak = float(np.percentile(level, 99))
    times = np.arange(len(level)) / fps
    starts, ends = [], []
    for a, b in joined:
        if b - a < PHRASE_MIN:
            continue
        inside = level[(times >= a) & (times < b)]
        loud = float(np.clip(1 + (inside.mean() - peak) / PHRASE_DB, 0, 1))
        starts.append([a, loud])
        ends.append([b, loud])
    return starts, ends


def per_beat(values_db: np.ndarray, fps: float, beats: list[float]) -> np.ndarray:
    """Mean of a frame series (dB) over each beat."""
    values = np.asarray(values_db, dtype=np.float64)
    edges = [*beats, beats[-1] + (beats[-1] - beats[-2] if len(beats) > 1 else 0.5)]
    out = []
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        chunk = values[int(a * fps) : max(int(b * fps), int(a * fps) + 1)]
        out.append(float(chunk.mean()) if chunk.size else float(values.min(initial=0)))
    return np.array(out)


def structure(
    timeline: dict[str, Any], mix_db: np.ndarray | None = None, fps: float = 100.0
) -> dict[str, list[list[float]]]:
    """Bars, sections, drops and builds from the timeline; stops, surges and
    falls from the mix's loudness (mix_db per frame at fps) when given."""
    beats = [float(b) for b in timeline.get("beats") or []]
    downbeats = [float(d) for d in timeline.get("downbeats") or []]
    sections = [
        s for s in timeline.get("sections") or [] if s["label"] not in ("start", "end")
    ]
    starts = {round(float(s["start"]), 1) for s in sections}
    found: dict[str, list[list[float]]] = {
        # A bar where a section starts counts more.
        "bar": [
            [d, 1.0 if any(abs(d - s) < 0.3 for s in starts) else 0.6]
            for d in downbeats
        ],
        "section": [],
        "drop": [],
        "build": [],
        "stop": [],
        "surge": [],
    }
    heard: set[str] = set()
    previous = None
    for s in sections:
        if s["label"] == previous:
            continue
        # A label heard before is (probably) a return: weaker.
        found["section"].append(
            [float(s["start"]), 0.6 if s["label"] in heard else 1.0]
        )
        heard.add(s["label"])
        previous = s["label"]
    for d in timeline.get("drops") or []:
        if d["strength"] < DROP_STRENGTH:
            continue
        found["drop"].append([float(d["time"]), float(d["strength"])])
        build = d.get("build_start")
        if build is not None and build < d["time"]:
            found["build"].append([float(build), float(d["strength"])])
    if mix_db is not None and len(beats) > 8:
        rms = per_beat(mix_db, fps, beats)
        floor = np.percentile(rms, 25)
        meter = max(4, round(len(beats) / max(len(downbeats), 1)))
        window = max(4, 2 * meter)
        last = -10.0
        for i in range(window, len(rms) - 1):
            before = rms[i - window : i].mean()
            if (
                before >= floor
                and rms[i] < before - STOP_DB
                and rms[i + 1 : i + 4].max(initial=-99) > before - 6
                and beats[i] - last > 1
            ):
                last = beats[i]
                found["stop"].append([beats[i], min(1.0, 0.5 + (before - rms[i]) / 40)])
        bars = [d for d in downbeats if beats[0] - 0.05 <= d]
        bar_rms = [
            rms[(np.asarray(beats) >= a) & (np.asarray(beats) < b)].mean()
            for a, b in zip(bars[:-1], bars[1:], strict=True)
            if ((np.asarray(beats) >= a) & (np.asarray(beats) < b)).any()
        ]
        span = 4
        last_change = -1e9
        for b in range(span, len(bar_rms) - span + 1):
            delta = float(
                np.mean(bar_rms[b : b + span]) - np.mean(bar_rms[b - span : b])
            )
            if abs(delta) >= SURGE_DB and bars[b] - last_change > 4 * (
                bars[1] - bars[0]
            ):
                last_change = bars[b]
                if delta > 0:
                    found["surge"].append([bars[b], min(1.0, 0.3 + delta / 15)])
    return found


def document(
    duration: float,
    events: dict[str, list[list[float]]],
    signals: dict[str, Any],
    separation: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The served file, with every name checked against the language."""
    for name in events:
        if not NAME.match(name):
            raise ValueError(f"event name {name!r} is not ^[a-z][a-z0-9_]*$")
    return {
        "version": EVENTS_VERSION,
        "duration": duration,
        "separation": separation or {},
        "events": {name: merge(points) for name, points in sorted(events.items())},
        "signals": signals,
    }
