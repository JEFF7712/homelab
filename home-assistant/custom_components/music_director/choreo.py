"""Music Mode cues from a song timeline (song-timeline service).

Labelled sections set the song section the reactive tracker used to guess:
choruses, solos and instrumentals are loud, verses normal, intros, bridges
and outros quiet, and a break goes near dark (blackout) until the next
section hits on its downbeat with the strip flash. Section cues carry their
label too, so choruses, bridges and outros can take their own colour.
Section starts sit on downbeats, so the bulbs change on the first beat of a
bar. Each drop gets a build-up bar (the lights dim to quiet a bar before)
and the drop itself (loud plus the strip flash); in songs that light the
neon sign, the sign goes dark for the build bar and comes back on the drop.

Timelines from schema 2 carry each stem's loudness: the bulbs follow the
vocals (vocals cues), each strip follows its own stems (Follower.level),
and the last seconds blend into the next song's colours (blend cue).
Pure logic.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from .palette import CHOSEN_SOURCES, Palette, _toward
from .sections import BLACKOUT, LOUD, NORMAL, QUIET
from .sync import decode

SECTION_OF_LABEL = {
    "chorus": LOUD,
    "inst": LOUD,
    "solo": LOUD,
    "verse": NORMAL,
    "intro": QUIET,
    "outro": QUIET,
    "break": BLACKOUT,
    "bridge": QUIET,
}
# A section start this close to a downbeat moves onto it.
SNAP_SECONDS = 0.25
# The service marks a drop from a 1.8x jump in drums and bass (strength 0);
# below DROP_STRENGTH (about 2.2x) it is a fuller bar, not a drop, and gets
# no cue: an R&B song (Daniel Caesar's Get You) had two at 0.01-0.02.
# Drops weaker than BUILD_STRENGTH get the flash but not the build-up dim.
DROP_STRENGTH = 0.2
BUILD_STRENGTH = 0.3

# Vocals: the vocal stem's 2 s average against its own 90th percentile, on
# above VOCALS_ON and off below VOCALS_OFF, held at least VOCALS_DWELL
# seconds. Songs whose vocals never reach VOCALS_MIN_PEAK (of 255) are
# instrumental and get no vocal cues.
VOCALS_SMOOTH_SECONDS = 2.0
VOCALS_ON = 0.35
VOCALS_OFF = 0.2
VOCALS_DWELL = 8.0
VOCALS_MIN_PEAK = 20.0
# The lights start blending into the next song this long before the end.
BLEND_SECONDS = 8.0

SECTION, BUILD, DROP, SIGN_OFF, SIGN_ON = (
    "section",
    "build",
    "drop",
    "sign_off",
    "sign_on",
)
# The section after a break: it takes its own section and flashes.
HIT = "hit"
VOCALS = "vocals"
BLEND = "blend"
SECTION_KINDS = (SECTION, BUILD, DROP, HIT)


@dataclass(frozen=True)
class Cue:
    time: float
    kind: str
    # The section for section, build, drop and hit cues.
    section: str = NORMAL
    # The timeline label behind a section or hit cue (its colour).
    label: str = ""
    # Vocals cues: whether someone is singing from here on.
    on: bool = False


def _snap(time: float, downbeats: Sequence[float]) -> float:
    nearest = min(downbeats, key=lambda d: abs(d - time), default=time)
    return nearest if abs(nearest - time) <= SNAP_SECONDS else time


def _section_cues(timeline: dict[str, Any]) -> list[Cue]:
    downbeats = [float(t) for t in timeline.get("downbeats") or ()]
    cues: list[Cue] = []
    previous: tuple[str, str] | None = None
    for entry in timeline.get("sections") or ():
        label = str(entry.get("label"))
        section = SECTION_OF_LABEL.get(label)
        if section is None or (section, label) == previous:
            continue
        after_break = previous is not None and previous[0] == BLACKOUT
        previous = (section, label)
        start = _snap(float(entry["start"]), downbeats)
        cues.append(Cue(start, HIT if after_break else SECTION, section, label))
    return cues


def vocal_cues(stems: dict[str, Any] | None) -> list[Cue]:
    """Where the singing starts and stops, from the vocal stem's loudness."""
    if not stems or not stems.get("vocals"):
        return []
    fps = float(stems.get("fps") or 10)
    levels = decode(stems["vocals"])
    ordered = sorted(levels)
    peak = ordered[min(len(ordered) - 1, int(0.9 * len(ordered)))]
    if peak < VOCALS_MIN_PEAK:
        return []
    width = max(1, round(VOCALS_SMOOTH_SECONDS * fps))
    cues: list[Cue] = []
    singing: bool | None = None
    since = 0.0
    total = 0.0
    for index, value in enumerate(levels):
        total += value
        if index >= width:
            total -= levels[index - width]
        level = total / min(index + 1, width) / peak
        time = index / fps
        wanted = level >= VOCALS_ON if not singing else level >= VOCALS_OFF
        if singing is None:
            singing = wanted
            cues.append(Cue(0.0, VOCALS, on=wanted))
            since = 0.0
        elif wanted != singing and time - since >= VOCALS_DWELL:
            singing = wanted
            since = time
            cues.append(Cue(time, VOCALS, on=wanted))
    return cues


def plan(timeline: dict[str, Any], neon_sign: bool) -> list[Cue]:
    """Every cue for the song, in time order."""
    cues = _section_cues(timeline)
    for drop in timeline.get("drops") or ():
        if float(drop.get("strength", 0)) < DROP_STRENGTH:
            continue
        time = float(drop["time"])
        build = float(drop.get("build_start", time))
        builds = float(drop.get("strength", 0)) >= BUILD_STRENGTH and build < time
        # The build bar and the drop win over section starts inside them (a
        # chorus starting on the drop is the drop).
        start = build if builds else time - 1.0
        cues = [
            c
            for c in cues
            if not (c.kind in (SECTION, HIT) and start <= c.time < time + 1.0)
        ]
        if builds:
            cues.append(Cue(build, BUILD, QUIET))
            if neon_sign:
                cues.append(Cue(build, SIGN_OFF))
        cues.append(Cue(time, DROP, LOUD))
        if neon_sign:
            cues.append(Cue(time, SIGN_ON))
        # Back to the labelled section once the drop is over is the next
        # section cue's job; until then the drop holds loud.
    cues += vocal_cues(timeline.get("stems"))
    duration = float(timeline.get("duration") or 0)
    if duration > 4 * BLEND_SECONDS:
        cues.append(Cue(duration - BLEND_SECONDS, BLEND))
    return sorted(cues, key=lambda c: (c.time, c.kind))


# Section colours from song timelines: a chorus moves to the cover's second
# colour (or this far round from the primary), a bridge to a contrasting
# hue, an outro leans this much toward warm orange. Verses, intros and the
# rest keep the song's colour.
CHORUS_SHIFT = 40.0
BRIDGE_SHIFT = 150.0
OUTRO_WARM_HUE = 50.0
OUTRO_WARMTH = 0.5


def section_variant(palette: Palette, label: str) -> Palette:
    """The palette for a timeline section label. Chosen colours (pins, the
    manual colour, overrides) stay as picked."""
    if palette.source in CHOSEN_SOURCES or palette.rgb is not None:
        return palette
    if label == "chorus":
        hue = palette.related[0] if palette.related else palette.hue + CHORUS_SHIFT
    elif label == "bridge":
        hue = palette.hue + BRIDGE_SHIFT
    elif label == "outro":
        hue = _toward(palette.hue, OUTRO_WARM_HUE, OUTRO_WARMTH)
    else:
        return palette
    rest = tuple(h for h in (palette.hue, *palette.related) if h != hue)
    return replace(palette, hue=hue % 360.0, related=rest[:2])


def due(cues: Sequence[Cue], after: float, until: float) -> list[Cue]:
    """Cues with after < time <= until."""
    return [c for c in cues if after < c.time <= until]


def _last(cues: Sequence[Cue], time: float, kinds: Sequence[str]) -> Cue | None:
    found = None
    for cue in cues:
        if cue.time > time:
            break
        if cue.kind in kinds:
            found = cue
    return found


def section_at(cues: Sequence[Cue], time: float) -> str:
    """The section in force at a song time (for joining mid-song)."""
    cue = _last(cues, time, SECTION_KINDS)
    return cue.section if cue else NORMAL


def joined_at(cues: Sequence[Cue], time: float) -> list[Cue]:
    """The state in force at a song time, as cues: the section with its
    label, and the vocals when known."""
    section = _last(cues, time, SECTION_KINDS)
    label = _last(cues, time, (SECTION, HIT))
    joined = [
        Cue(
            time,
            SECTION,
            section.section if section else NORMAL,
            label.label if label else "",
        )
    ]
    vocals = _last(cues, time, (VOCALS,))
    if vocals is not None:
        joined.append(Cue(time, VOCALS, on=vocals.on))
    return joined


# Re-check the alignment this often while following, and give up (back to
# the reactive tracker) after this many failed re-checks in a row: a pause,
# a seek the window cannot place, or a different song than the timeline's.
RESYNC_SECONDS = 30.0
MAX_MISSES = 3
# Until the first match, try again this often.
RETRY_SECONDS = 5.0


class Follower:
    """One song's timeline: its cues, its envelope and where the song is.

    Song time is now - origin once aligned (origin is the monotonic time of
    song time 0). step() hands out each cue once, in order; the first step
    after an alignment hands out the state in force instead, so joining
    mid-song lands in the right section.
    """

    def __init__(self, timeline: dict[str, Any], neon_sign: bool) -> None:
        self.cues = plan(timeline, neon_sign)
        envelope = timeline.get("envelope") or {}
        self.envelope = decode(envelope.get("data", ""))
        stems = timeline.get("stems") or {}
        self.stem_fps = float(stems.get("fps") or 10)
        self.stems = {
            name: decode(stems[name])
            for name in ("drums", "bass", "vocals", "other")
            if stems.get(name)
        }
        self._peaks = {
            name: sorted(levels)[int(0.9 * (len(levels) - 1))]
            for name, levels in self.stems.items()
        }
        self.origin: float | None = None
        self.confidence = 0.0
        self.checked = 0.0
        self.misses = 0
        self._last: float | None = None

    @property
    def aligned(self) -> bool:
        return self.origin is not None

    def wants_check(self, now: float) -> bool:
        interval = RESYNC_SECONDS if self.aligned else RETRY_SECONDS
        return now - self.checked >= interval

    def checked_at(self, now: float, window_start: float, found: Any) -> None:
        """Record an alignment attempt for the window starting at
        window_start (found: sync.Alignment or None)."""
        self.checked = now
        if found is None:
            if self.aligned:
                self.misses += 1
                if self.misses >= MAX_MISSES:
                    self.origin = None
                    self._last = None
            return
        self.misses = 0
        self.confidence = found.confidence
        origin = window_start - found.song_time
        if self.origin is None or abs(origin - self.origin) > 0.5:
            # New alignment or a jump (seek): rejoin at the state in force.
            self._last = None
        self.origin = origin

    def song_time(self, now: float) -> float | None:
        return None if self.origin is None else now - self.origin

    def step(self, now: float) -> list[Cue]:
        time = self.song_time(now)
        if time is None:
            return []
        if self._last is None:
            self._last = time
            return joined_at(self.cues, time)
        cues = due(self.cues, self._last, time)
        self._last = max(self._last, time)
        return cues

    def level(
        self, now: float, names: Sequence[str], window: float = 0.5
    ) -> float | None:
        """How loud the named stems are over the last window seconds, 0-1,
        each against its own 90th percentile in this song: the stored scale
        is shared, so vocals under a heavy bass line would otherwise never
        move their strip (Freestyle 2: bass averages 189, vocals 40). None
        without stems or alignment."""
        time = self.song_time(now)
        present = [n for n in names if n in self.stems and self._peaks.get(n)]
        if time is None or not present:
            return None
        end = int(time * self.stem_fps)
        start = max(0, end - max(1, round(window * self.stem_fps)))
        shares = []
        for name in present:
            frames = self.stems[name][start:end]
            if frames:
                shares.append(min(1.0, sum(frames) / len(frames) / self._peaks[name]))
        return sum(shares) / len(shares) if shares else None
