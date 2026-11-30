"""Run services/song-timeline's standard-library tests with the repo suite.

timeline.py and jobs.py need no torch; analyzer.py and server.py run only in
the image, whose release build runs the same tests inside it.
"""

from __future__ import annotations

import sys
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1] / "services" / "song-timeline"
sys.path.insert(0, str(SERVICE))

from test_jobs import TestLibraryPaths, TestStore, TestWindow  # noqa: E402
from test_timeline import TestDrops, TestTimeline  # noqa: E402

__all__ = ["TestDrops", "TestLibraryPaths", "TestStore", "TestTimeline", "TestWindow"]
