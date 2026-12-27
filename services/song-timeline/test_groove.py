from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import groove
import jobs

# 120 BPM, 4/4: 16 two-second bars, a verse then a chorus.
BEATS = [i * 0.5 for i in range(64)]
TIMELINE = {
    "duration": 32.0,
    "beats": BEATS,
    "downbeats": BEATS[::4],
    "sections": [
        {"start": 0.0, "end": 16.0, "label": "verse"},
        {"start": 16.0, "end": 32.0, "label": "chorus"},
    ],
}


def kicks(skip: float | None = None) -> list[list[float]]:
    """Four on the floor, one beat left out."""
    return [[t, 1.0] for t in BEATS if t != skip]


class TestGroove(unittest.TestCase):
    def test_grid_and_sections_snap_to_bars(self) -> None:
        g = groove.grid(TIMELINE)
        self.assertEqual((len(g.bars), g.meter), (16, 4))
        self.assertEqual(
            [(s.first_bar, s.last_bar) for s in groove.spans(TIMELINE, g)],
            [(1, 8), (9, 16)],
        )

    def test_a_later_section_in_the_same_bar_wins(self) -> None:
        timeline = {
            **TIMELINE,
            "sections": [
                {"start": 0.0, "end": 1.0, "label": "intro"},
                {"start": 0.5, "end": 16.0, "label": "verse"},
            ],
        }
        spans = groove.spans(timeline, groove.grid(timeline))
        self.assertEqual([(s.first_bar, s.last_bar) for s in spans], [(1, 8)])

    def test_a_skipped_kick_is_found_and_the_rest_snap(self) -> None:
        made = groove.add({"version": 3, "events": {"kick": kicks(skip=9.0)}}, TIMELINE)
        self.assertEqual(made["groove"], groove.GROOVE_VERSION)
        self.assertEqual([t for t, _ in made["events"]["kick_missing"]], [9.0])
        self.assertEqual(len(made["events"]["kick_groove"]), 63)
        # The served streams stay as they were.
        self.assertEqual(len(made["events"]["kick"]), 63)
        # Recomputing replaces the groove streams rather than adding to them.
        again = groove.add(made, TIMELINE)
        self.assertEqual(again["events"], made["events"])

    def test_no_beats_leaves_the_file_alone(self) -> None:
        document = {"version": 3, "events": {"kick": kicks()}}
        self.assertEqual(groove.add(document, {"duration": 1.0}), document)


class TestStoredGrooves(unittest.TestCase):
    """Files saved before the groove rules (or under older ones) get them on
    their first read, once."""

    def test_old_files_gain_grooves_on_read_and_keep_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = jobs.Store(Path(directory))
            store.save("a", TIMELINE)
            path = Path(directory) / jobs.events_name("a")
            path.write_text('{"version": 3, "events": {"kick": [[0.0, 1.0]]}}')
            served = store.events("a")
            self.assertEqual(served["groove"], groove.GROOVE_VERSION)
            self.assertIn("kick_groove", served["events"])
            self.assertIn('"groove"', path.read_text())

    def test_saved_events_carry_grooves(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = jobs.Store(Path(directory))
            store.save("a", TIMELINE, {"version": 3, "events": {"kick": kicks(9.0)}})
            stored = (Path(directory) / jobs.events_name("a")).read_text()
            self.assertIn('"kick_missing"', stored)


if __name__ == "__main__":
    unittest.main()
