"""Room show hand-over decisions for shared Music Mode."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path

PACKAGE_DIR = (
    Path(__file__).resolve().parents[1]
    / "home-assistant"
    / "custom_components"
    / "music_director"
)
if "music_director" not in sys.modules:
    package = types.ModuleType("music_director")
    package.__path__ = [str(PACKAGE_DIR)]
    sys.modules["music_director"] = package
roomshow = importlib.import_module("music_director.roomshow")

READY = {
    "switched_on": True,
    "music_mode": True,
    "playing": True,
    "show": "abc",
    "aligned": True,
    "ledfx_manual": False,
    "external_ledfx": False,
    "strips": ["dining-room-strip"],
}


class TestRoomShow(unittest.TestCase):
    def test_runs_only_when_every_condition_holds(self) -> None:
        self.assertIsNone(roomshow.blocked(**READY))
        for change, reason in [
            ({"switched_on": False}, "off"),
            ({"music_mode": False}, "music mode off"),
            ({"ledfx_manual": True}, "ledfx manual"),
            ({"external_ledfx": True}, "another player's ledfx"),
            ({"playing": False}, "not playing"),
            ({"show": None}, "no show"),
            ({"aligned": False}, "syncing"),
            ({"strips": []}, "no strips"),
        ]:
            with self.subTest(change=change):
                self.assertEqual(roomshow.blocked(**(READY | change)), reason)

    def test_wall_origin_carries_song_time_across_clocks(self) -> None:
        # Song time 0 was 42 s ago on the monotonic clock.
        self.assertEqual(
            roomshow.wall_origin(958.0, 1000.0, 1_700_000_000.0), 1_699_999_958.0
        )

    def test_only_mapped_strips_are_handed_over(self) -> None:
        outputs = {
            "dining-room-strip": "dining",
            "kitchen-counter-led-strip": "counter",
        }
        self.assertEqual(
            roomshow.covered(["living-room-matrix", "dining-room-strip"], outputs),
            ["dining-room-strip"],
        )
