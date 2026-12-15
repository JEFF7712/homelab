"""Arrivals: where the music lands, on synthetic grids and features."""

from __future__ import annotations

import unittest

import numpy as np

from scripts.musicir import arrivals, layers

BEAT = 0.5


def grid(bars: int) -> layers.Grid:
    return layers.Grid(
        bpm=120.0,
        beats=[i * BEAT for i in range(bars * 4)],
        bars=[
            layers.Bar(
                number=b + 1,
                start=b * 2.0,
                end=b * 2.0 + 2.0,
                first_beat=b * 4,
                beats=4,
            )
            for b in range(bars)
        ],
        meter=4,
        pickup_beats=0,
        irregular=[],
    )


def features(bars: int, loud_from: int | None = None) -> dict[str, np.ndarray]:
    level = np.full(bars * 4, -40.0)
    if loud_from is not None:
        level[loud_from * 4 :] = -10.0
    return {"drums_rms_db": level, "bass_rms_db": level - 3}


def section(sid: str, first: int, last: int) -> layers.Section:
    return layers.Section(
        id=sid,
        label="verse",
        first_bar=first,
        last_bar=last,
        start=(first - 1) * 2.0,
        end=last * 2.0,
    )


class ArrivalsTest(unittest.TestCase):
    def test_a_low_end_jump_is_one_arrival_on_its_downbeat(self) -> None:
        found = arrivals.find([], grid(16), features(16, loud_from=8))
        self.assertEqual([a.bar for a in found], [9])
        self.assertEqual(found[0].time, 16.0)
        self.assertIn("drums and bass", found[0].what)

    def test_a_detector_just_early_for_the_downbeat_means_that_bar(self) -> None:
        moment = layers.Moment(13.9, "bass in", "", 0.35)
        found = arrivals.find([moment], grid(16), features(16))
        self.assertEqual([(a.bar, a.what) for a in found], [(8, "bass in")])

    def test_a_quiet_change_is_not_an_arrival(self) -> None:
        moment = layers.Moment(8.0, "vocals out", "", 0.45)
        self.assertEqual(arrivals.find([moment], grid(16), features(16)), [])

    def test_a_section_starting_a_bar_early_gets_a_note(self) -> None:
        g = grid(16)
        found = arrivals.find(
            [layers.Moment(16.0, "bass in", "", 0.35)], g, features(16)
        )
        notes = arrivals.section_notes(found, [section("S3", 8, 12)], g)
        self.assertEqual(
            notes,
            ["S3 starts at [28] but the music lands at [32] (bass in, 4 beats later)"],
        )
        # A section starting on the arrival needs no note.
        self.assertEqual(arrivals.section_notes(found, [section("S3", 9, 12)], g), [])


if __name__ == "__main__":
    unittest.main()
