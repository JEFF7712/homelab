"""Event streams for the effect language: the agreed shape (sorted seconds
with strengths, duplicates merged, names the language accepts) and the
structural events on the synthetic song of test_musicir_layers."""

import unittest

import numpy as np

from scripts.musicir import events, layers
from tests.test_musicir_layers import song


class TestEvents(unittest.TestCase):
    def test_merge_sorts_and_joins_points_within_30_ms(self) -> None:
        self.assertEqual(
            events.merge([[1.02, 0.4], [1.0, 0.9], [0.5, 0.2], [1.04, 0.3]]),
            [[0.5, 0.2], [1.0, 0.9], [1.04, 0.3]],
        )

    def test_structure_marks_bars_sections_stops_and_lyrics(self) -> None:
        timeline, features = song()
        timeline["drops"] = [
            {"time": 48.0, "build_start": 46.0, "strength": 0.8},
            {"time": 20.0, "build_start": 18.0, "strength": 0.1},
        ]
        g = layers.grid(timeline)
        found = layers.sections(timeline, g, features)
        moments = layers.moments(timeline, g, features, found)
        result = events.build(
            {
                "timeline": timeline,
                "grid": g,
                "sections": found,
                "moments": moments,
                "enrichment": {
                    "lyrics": {
                        "synced": [{"t": 2.0, "line": "first"}, {"t": 5.0, "line": ""}]
                    }
                },
            },
            {"events": {"kick": [[0.0, 1.0], [0.01, 0.5]]}, "signals": {"fps": 100}},
        )
        e = result["events"]
        self.assertEqual(len(e["bar"]), 32)
        self.assertEqual([t for t, _ in e["section"]], [0.0, 16.0, 32.0, 48.0])
        # New parts are strong, returns weaker.
        self.assertEqual([s for _, s in e["section"]], [1.0, 1.0, 0.6, 0.6])
        self.assertEqual(e["drop"], [[48.0, 0.8]])  # the weak one gets no cue
        self.assertEqual(e["build"], [[46.0, 0.8]])
        self.assertEqual([t for t, _ in e["stop"]], [47.5])
        self.assertEqual(e["lyric"], [[2.0, 1.0]])
        self.assertEqual(e["kick"], [[0.0, 1.0]])
        self.assertEqual(result["signals"], {"fps": 100})
        for name, points in e.items():
            self.assertRegex(name, events.NAME)
            self.assertEqual(points, sorted(points))

    def test_drum_onsets_are_labelled_by_the_bands_that_rise(self) -> None:
        fps = 100.0
        n = 400
        onset = np.zeros(n)
        bands = {k: np.zeros(n) for k in ("kick", "snare", "hat")}
        # A kick at 0.5 s, a snare at 1.5 s, a kick with a hat at 2.5 s and
        # a kick whose harmonics reach the snare band at 3.5 s.
        for frame, rises in (
            (50, {"kick": 1.0}),
            (150, {"snare": 1.0}),
            (250, {"kick": 1.0, "hat": 1.0}),
            (350, {"kick": 1.0, "snare": 0.5}),
        ):
            onset[frame] = 1.0
            for band, value in rises.items():
                bands[band][frame] = value
        for band in bands.values():
            band += 0.01  # a floor, so the 95th percentile is the hits
        found = events.drum_hits({"fps": np.float32(fps), "onset": onset, **bands})
        self.assertEqual([t for t, _ in found["kick"]], [0.5, 2.5, 3.5])
        self.assertEqual([t for t, _ in found["snare"]], [1.5])
        self.assertEqual([t for t, _ in found["hat"]], [2.5])

    def test_names_the_language_cannot_address_are_refused(self) -> None:
        timeline, features = song()
        g = layers.grid(timeline)
        found = layers.sections(timeline, g, features)
        with self.assertRaises(ValueError):
            events.build(
                {
                    "timeline": timeline,
                    "grid": g,
                    "sections": found,
                    "moments": [],
                    "enrichment": {},
                },
                {"events": {"vocal.note": []}},
            )


if __name__ == "__main__":
    unittest.main()
