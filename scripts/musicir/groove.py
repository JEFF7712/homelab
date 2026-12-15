"""Each section's drum groove and where it breaks: the song-timeline
service's rules (services/song-timeline/groove.py), which every served
events file carries; scripts/musicir runs them on its own sections."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/song-timeline"))
from groove import (  # noqa: E402
    DRUM_PARTS,
    FILL_HITS,
    GROOVE_PARTS,
    MISSING_PARTS,
    PATTERN_SHARE,
    deviations,
    nearest,
    pattern,
    slot_shares,
    slot_times,
    snap,
    streams,
)

__all__ = [
    "DRUM_PARTS",
    "FILL_HITS",
    "GROOVE_PARTS",
    "MISSING_PARTS",
    "PATTERN_SHARE",
    "deviations",
    "nearest",
    "pattern",
    "slot_shares",
    "slot_times",
    "snap",
    "streams",
]
