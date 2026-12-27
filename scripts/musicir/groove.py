"""Each section's drum groove and where it breaks: the song-timeline
service's rules (services/song-timeline/groove.py), which every served
events file carries; scripts/musicir runs them on its own sections."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/song-timeline"))
from groove import deviations, pattern, streams  # noqa: E402

__all__ = ["deviations", "pattern", "streams"]
