"""Representation layers on a synthetic song whose structure is known:
verse, chorus, verse, louder chorus with drums, and a one-beat stop."""

import unittest

import numpy as np

from scripts.musicir import layers

BEAT = 0.5  # 120 BPM, 4/4
BARS = 32


def song() -> tuple[dict, dict]:
    beats = [i * BEAT for i in range(BARS * 4)]
    timeline = {
        "bpm": 120,
        "duration": BARS * 4 * BEAT,
        "beats": beats,
        "downbeats": beats[::4],
        "sections": [
            {"start": 0.0, "end": 16.0, "label": "verse"},
            {"start": 16.0, "end": 32.0, "label": "chorus"},
            {"start": 32.0, "end": 48.0, "label": "verse"},
            {"start": 48.0, "end": 64.0, "label": "chorus"},
        ],
        "drops": [],
    }
    n = len(beats)
    rng = np.random.default_rng(3)
    chroma = np.zeros((12, n))
    for i in range(n):
        bar = i // 4
        # Verses cycle A minor-ish, choruses C major-ish, per bar.
        root = (9, 5, 0, 7)[bar % 4] if (bar // 8) % 2 == 0 else (0, 7, 9, 5)[bar % 4]
        for step in (0, 4, 7):
            chroma[(root + step) % 12, i] = 1.0
    chroma += 0.05 * rng.random(chroma.shape)
    mfcc = np.tile(np.linspace(1, 2, 13)[:, None], (1, n)) + 0.01 * rng.random((13, n))
    chorus = np.array([((i // 32) % 2 == 1) for i in range(n)])
    last_chorus = np.arange(n) >= 96
    mix = np.where(chorus, -10.0, -16.0)
    mix[95] = -45.0  # one silent beat right before the last chorus
    drums = np.where(last_chorus, -12.0, -60.0)
    features = {
        "mix_rms_db": mix,
        "vocals_rms_db": np.full(n, -14.0),
        "drums_rms_db": drums,
        "bass_rms_db": np.where(chorus, -14.0, -20.0),
        "other_rms_db": np.full(n, -18.0),
        "mix_onsets_per_beat": np.where(last_chorus, 4.0, 1.0),
        "mix_centroid_hz": np.where(chorus, 3000.0, 1500.0),
        "mix_width": np.full(n, 0.3),
        "vocals_f0_hz": np.where(chorus, 440.0, 220.0),
        "chroma": chroma,
        "mfcc": mfcc,
    }
    return timeline, features


class TestLayers(unittest.TestCase):
    def setUp(self) -> None:
        self.timeline, self.features = song()
        self.grid = layers.grid(self.timeline)
        self.sections = layers.sections(self.timeline, self.grid, self.features)

    def test_grid_addresses_bars_and_beats(self) -> None:
        self.assertEqual((self.grid.meter, len(self.grid.bars)), (4, BARS))
        self.assertEqual(self.grid.address(0.0), "1.1")
        self.assertEqual(self.grid.address(17.0), "9.3")
        self.assertEqual(self.grid.beat_index(17.0), 34)

    def test_repeats_group_and_returns_say_what_changed(self) -> None:
        self.assertEqual(
            [s.group.rstrip("'") for s in self.sections], ["A1", "B1", "A2", "B2"]
        )
        last = self.sections[3]
        self.assertTrue(last.group.endswith("'"))
        self.assertIn("drums absent -> full", last.changes)
        self.assertEqual(self.sections[1].words["brightness"], "brilliant")
        self.assertEqual(self.sections[1].vocal_register, "high")

    def test_an_overlapped_section_is_described_from_the_bars_it_keeps(self) -> None:
        timeline = dict(self.timeline)
        # The analyser lets the first verse run 4 s into the chorus.
        timeline["sections"] = [
            {"start": 0.0, "end": 20.0, "label": "verse"},
            *self.timeline["sections"][1:],
        ]
        found = layers.sections(timeline, self.grid, self.features)
        verse, chorus = found[0], found[1]
        self.assertEqual((verse.last_bar, verse.end), (8, chorus.start))
        self.assertEqual(verse.detected_end, 20.0)
        # Only the quiet verse bars count: none of the louder chorus.
        self.assertEqual(verse.words["energy"], self.sections[0].words["energy"])

    def test_a_stem_far_under_the_mix_is_absent_whatever_its_own_range(self) -> None:
        features = dict(self.features)
        # Bleed: a steady vocal stem 40 dB under the mix, "loud" against itself.
        features["vocals_rms_db"] = np.full(len(self.grid.beats), -56.0)
        found = layers.sections(self.timeline, self.grid, features)
        self.assertTrue(all(s.stems["vocals"] == "absent" for s in found))
        self.assertLess(found[0].to_mix["vocals"], -30)

    def test_the_silent_beat_is_a_stop(self) -> None:
        found = layers.moments(self.timeline, self.grid, self.features, self.sections)
        stops = [m for m in found if m.kind == "stop"]
        self.assertEqual([self.grid.address(m.time) for m in stops], ["24.4"])
        # The last chorus's surge, section change and drums arrive together:
        # one moment, ranked above any of them alone.
        entry = next(m for m in found if "drums in" in m.kind)
        self.assertEqual(entry.kind, "surge + section + drums in")
        self.assertEqual(self.grid.address(entry.time), "25.1")
        # Only the stop just before it (the classic drop setup) ranks as high.
        self.assertIn(entry, found[:2])
        self.assertEqual({m.kind for m in found[:2]}, {"stop", entry.kind})

    def test_key_from_chroma(self) -> None:
        c_major = layers.MAJOR.copy()
        self.assertEqual(layers.key_of(c_major)[0], "C major")
        self.assertEqual(layers.key_of(np.roll(layers.MINOR, 9))[0], "A minor")

    def test_lyrics_land_in_their_sections(self) -> None:
        lines = layers.lyric_lines(
            {
                "synced": [
                    {"t": 17.0, "line": "hook"},
                    {"t": 2.0, "line": "first"},
                    {"t": 5.0, "line": ""},
                ]
            },
            self.grid,
            self.sections,
        )
        self.assertEqual(lines["S1"], [("2.1", "first")])
        self.assertEqual(lines["S2"], [("9.3", "hook")])


if __name__ == "__main__":
    unittest.main()
