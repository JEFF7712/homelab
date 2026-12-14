"""Research event files: the song-timeline service's events with lyric
lines and group-based section strengths added (the drum, phrase and
structure rules are tested in services/song-timeline/test_eventstreams.py),
on the synthetic song of test_musicir_layers."""

import unittest

from scripts.musicir import events, layers
from tests.test_musicir_layers import song


class TestEvents(unittest.TestCase):
    def setUp(self) -> None:
        self.timeline, self.features = song()
        self.grid = layers.grid(self.timeline)
        self.sections = layers.sections(self.timeline, self.grid, self.features)

    def build(self, service: dict, lyrics: dict | None = None) -> dict:
        return events.build(
            {
                "timeline": self.timeline,
                "sections": self.sections,
                "enrichment": {"lyrics": lyrics} if lyrics else {},
            },
            service,
        )

    def test_service_events_and_signals_pass_through_merged(self) -> None:
        result = self.build(
            {
                "events": {"kick": [[0.01, 0.5], [0.0, 1.0]], "bar": [[0.0, 1.0]]},
                "signals": {"fps": 100, "vocals": "AAA="},
            }
        )
        self.assertEqual(result["events"]["kick"], [[0.0, 1.0]])
        self.assertEqual(result["signals"], {"fps": 100, "vocals": "AAA="})
        self.assertEqual(result["duration"], self.timeline["duration"])

    def test_lyrics_and_group_strengths_are_added(self) -> None:
        result = self.build(
            {"events": {"section": [[0.0, 1.0]]}},
            {"synced": [{"t": 2.0, "line": "first"}, {"t": 5.0, "line": ""}]},
        )
        self.assertEqual(result["events"]["lyric"], [[2.0, 1.0]])
        # Repetition groups replace the service's label-based guess.
        self.assertEqual(
            result["events"]["section"],
            [[0.0, 1.0], [16.0, 1.0], [32.0, 0.6], [48.0, 0.6]],
        )
        for name, points in result["events"].items():
            self.assertRegex(name, events.NAME)
            self.assertEqual(points, sorted(points))

    def test_names_the_language_cannot_address_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.build({"events": {"vocal.note": []}})


if __name__ == "__main__":
    unittest.main()
