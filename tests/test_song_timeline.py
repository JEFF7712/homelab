"""Run services/song-timeline's standard-library tests with the repo suite.

timeline.py, jobs.py and eventstreams.py need no torch; analyzer.py and server.py run only in
the image, whose release build runs the same tests inside it.
"""

from __future__ import annotations

import sys
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1] / "services" / "song-timeline"
sys.path.insert(0, str(SERVICE))

from test_eventstreams import (  # noqa: E402
    TestDrumHits,
    TestDrumPieces,
    TestInstruments,
    TestPhrases,
    TestStructure,
)
from test_groove import TestGroove, TestStoredGrooves  # noqa: E402
from test_jobs import (  # noqa: E402
    TestClaims,
    TestEvents,
    TestLibraryPaths,
    TestRich,
    TestStore,
    TestVersions,
    TestWindow,
)
from test_timeline import TestDrops, TestStems, TestTempo, TestTimeline  # noqa: E402

__all__ = [
    "TestClaims",
    "TestDrumHits",
    "TestDrumPieces",
    "TestInstruments",
    "TestEvents",
    "TestGroove",
    "TestPhrases",
    "TestStructure",
    "TestDrops",
    "TestLibraryPaths",
    "TestRich",
    "TestStems",
    "TestStore",
    "TestStoredGrooves",
    "TestTempo",
    "TestTimeline",
    "TestVersions",
    "TestWindow",
]
