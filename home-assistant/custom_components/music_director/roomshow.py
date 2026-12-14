"""Room shows: authored Music Studio scores played on the shared strips.

The room-show player (gitops/websites/music-studio/room-show.mjs) knows
which songs have a show by their timeline. While Music Room Shows is on,
the playing song has a show and its timeline is in sync, the director
hands the covered strips from LedFx to the player and renews the player's
lease every second with where song time 0 falls on the wall clock. Any
other state releases the strips back to LedFx. Pure decisions; the
director does the I/O.
"""

from __future__ import annotations

from collections.abc import Iterable

HEARTBEAT_SECONDS = 1.0
OUTPUTS = ("windows", "bars", "dining", "counter")
# Player refusals in a row before the song is left to LedFx.
MAX_REFUSALS = 3


def wall_origin(origin: float, monotonic_now: float, wall_now: float) -> float:
    """Song time 0 (origin, on this host's monotonic clock) as Unix time,
    for the player on another host. Both hosts keep NTP time."""
    return wall_now - (monotonic_now - origin)


def covered(active: Iterable[str], outputs: dict[str, str]) -> list[str]:
    """The taking-part strips (LedFx virtuals) the player can drive."""
    return [virtual for virtual in active if virtual in outputs]


def blocked(
    *,
    switched_on: bool,
    music_mode: bool,
    playing: bool,
    show: str | None,
    aligned: bool,
    ledfx_manual: bool,
    external_ledfx: bool,
    strips: list[str],
) -> str | None:
    """Why the room show cannot run now, or None when it can. The reason
    is published on the Music Mode sensor."""
    if not switched_on:
        return "off"
    if not music_mode:
        return "music mode off"
    if ledfx_manual:
        return "ledfx manual"
    if external_ledfx:
        return "another player's ledfx"
    if not playing:
        return "not playing"
    if show is None:
        return "no show"
    if not aligned:
        return "syncing"
    if not strips:
        return "no strips"
    return None
