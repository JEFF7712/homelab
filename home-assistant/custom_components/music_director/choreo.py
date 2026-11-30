"""Music Mode cues from a song timeline (song-timeline service).

Labelled sections set the song section the reactive tracker used to guess:
choruses, solos and instrumentals are loud, verses normal, intros, breaks,
bridges and outros quiet. Section starts sit on downbeats, so the bulbs
change on the first beat of a bar. Each drop gets a build-up bar (the
lights dim to quiet a bar before) and the drop itself (loud plus the strip
flash); in songs that light the neon sign, the sign goes dark for the build
bar and comes back on the drop. Pure logic.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .sections import LOUD, NORMAL, QUIET
from .sync import decode

SECTION_OF_LABEL = {
    "chorus": LOUD,
    "inst": LOUD,
    "solo": LOUD,
    "verse": NORMAL,
    "intro": QUIET,
    "outro": QUIET,
    "break": QUIET,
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

SECTION, BUILD, DROP, SIGN_OFF, SIGN_ON = (
    "section",
    "build",
    "drop",
    "sign_off",
    "sign_on",
)


@dataclass(frozen=True)
class Cue:
    time: float
    kind: str
    # The section for section, build and drop cues.
    section: str = NORMAL


def _snap(time: float, downbeats: Sequence[float]) -> float:
    nearest = min(downbeats, key=lambda d: abs(d - time), default=time)
    return nearest if abs(nearest - time) <= SNAP_SECONDS else time


def plan(timeline: dict[str, Any], neon_sign: bool) -> list[Cue]:
    """Every cue for the song, in time order."""
    downbeats = [float(t) for t in timeline.get("downbeats") or ()]
    cues: list[Cue] = []
    previous = None
    for entry in timeline.get("sections") or ():
        section = SECTION_OF_LABEL.get(entry.get("label"))
        if section is None or section == previous:
            continue
        previous = section
        cues.append(Cue(_snap(float(entry["start"]), downbeats), SECTION, section))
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
            c for c in cues if not (c.kind == SECTION and start <= c.time < time + 1.0)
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
    return sorted(cues, key=lambda c: (c.time, c.kind))


def due(cues: Sequence[Cue], after: float, until: float) -> list[Cue]:
    """Cues with after < time <= until."""
    return [c for c in cues if after < c.time <= until]


def section_at(cues: Sequence[Cue], time: float) -> str:
    """The section in force at a song time (for joining mid-song)."""
    current = NORMAL
    for cue in cues:
        if cue.time > time:
            break
        if cue.kind in (SECTION, BUILD, DROP):
            current = cue.section
    return current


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
    after an alignment also hands out the section in force, so joining
    mid-song lands in the right section.
    """

    def __init__(self, timeline: dict[str, Any], neon_sign: bool) -> None:
        self.cues = plan(timeline, neon_sign)
        envelope = timeline.get("envelope") or {}
        self.envelope = decode(envelope.get("data", ""))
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
            # New alignment or a jump (seek): rejoin at the section in force.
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
            return [Cue(time, SECTION, section_at(self.cues, time))]
        cues = due(self.cues, self._last, time)
        self._last = max(self._last, time)
        return cues
