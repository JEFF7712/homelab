"""eventstreams: drum onsets labelled by band, structure from a timeline,
and the served file's shape. numpy only; the release runs it in the image."""

from __future__ import annotations

import unittest

import eventstreams
import numpy as np


class TestDrumHits(unittest.TestCase):
    def test_onsets_are_labelled_by_the_bands_that_rise(self) -> None:
        fps = 100.0
        onset = np.zeros(400)
        bands = {k: np.full(400, 0.01) for k in ("kick", "snare", "hat")}
        # A kick at 0.5 s, a snare at 1.5 s, a kick with a hat at 2.5 s and a
        # kick whose harmonics reach the snare band at 3.5 s.
        for frame, rises in (
            (50, {"kick": 1.0}),
            (150, {"snare": 1.0}),
            (250, {"kick": 1.0, "hat": 1.0}),
            (350, {"kick": 1.0, "snare": 0.5}),
        ):
            onset[frame] = 1.0
            for band, value in rises.items():
                bands[band][frame] = value
        found = eventstreams.drum_hits(onset, bands, fps)
        self.assertEqual([t for t, _ in found["kick"]], [0.5, 2.5, 3.5])
        self.assertEqual([t for t, _ in found["snare"]], [1.5])
        self.assertEqual([t for t, _ in found["hat"]], [2.5])
        self.assertIsInstance(found["kick"][0][0], float)

    def test_close_onsets_keep_the_stronger(self) -> None:
        onset = np.zeros(200)
        onset[100], onset[103] = 0.6, 1.0  # 30 ms apart, under HIT_GAP
        self.assertEqual(eventstreams.local_maxima(onset, 100.0).tolist(), [103])


class TestPhrases(unittest.TestCase):
    FPS = 100.0

    def test_singing_to_the_last_frame_keeps_the_final_phrase(self) -> None:
        vocals = np.full(500, -60.0)
        vocals[100:] = -12.0  # sings from 1 s to the end
        starts, ends = eventstreams.phrases(vocals, np.full(500, -10.0), self.FPS)
        self.assertEqual([t for t, _ in starts], [1.0])
        self.assertEqual([t for t, _ in ends], [5.0])

    def test_continuous_singing_is_one_phrase_and_silence_none(self) -> None:
        mix = np.full(300, -10.0)
        starts, ends = eventstreams.phrases(np.full(300, -12.0), mix, self.FPS)
        self.assertEqual((starts[0][0], ends[0][0]), (0.0, 3.0))
        self.assertEqual(
            eventstreams.phrases(np.full(300, -90.0), mix, self.FPS), ([], [])
        )

    def test_bleed_in_an_instrumental_is_not_singing(self) -> None:
        # The vocal stem only carries separation bleed, 35 dB under the mix:
        # loud against itself, but not sung.
        vocals = np.full(600, -80.0)
        vocals[100:300] = -45.0
        starts, _ = eventstreams.phrases(vocals, np.full(600, -10.0), self.FPS)
        self.assertEqual(starts, [])

    def test_short_gaps_join_and_short_phrases_drop(self) -> None:
        vocals = np.full(600, -80.0)
        vocals[100:200] = vocals[220:300] = -12.0  # 0.2 s gap: one phrase
        vocals[400:420] = -12.0  # 0.2 s: too short
        starts, ends = eventstreams.phrases(vocals, np.full(600, -10.0), self.FPS)
        self.assertEqual(
            [(s[0], e[0]) for s, e in zip(starts, ends, strict=True)], [(1.0, 3.0)]
        )


class TestStructure(unittest.TestCase):
    TIMELINE = {
        "duration": 64.0,
        "beats": [i * 0.5 for i in range(128)],
        "downbeats": [i * 2.0 for i in range(32)],
        "sections": [
            {"start": 0.0, "end": 16.0, "label": "verse"},
            {"start": 16.0, "end": 32.0, "label": "chorus"},
            {"start": 32.0, "end": 48.0, "label": "verse"},
            {"start": 48.0, "end": 64.0, "label": "chorus"},
        ],
        "drops": [
            {"time": 48.0, "build_start": 46.0, "strength": 0.8},
            {"time": 20.0, "build_start": 18.0, "strength": 0.1},
        ],
    }

    def test_bars_sections_drops_and_builds(self) -> None:
        found = eventstreams.structure(self.TIMELINE)
        self.assertEqual(len(found["bar"]), 32)
        self.assertEqual(found["bar"][8], [16.0, 1.0])  # a section starts there
        self.assertEqual(found["bar"][1], [2.0, 0.6])
        # A label heard before is a return: weaker.
        self.assertEqual(
            found["section"], [[0.0, 1.0], [16.0, 1.0], [32.0, 0.6], [48.0, 0.6]]
        )
        self.assertEqual(found["drop"], [[48.0, 0.8]])  # weak drops get none
        self.assertEqual(found["build"], [[46.0, 0.8]])

    def test_a_silent_beat_before_the_drop_is_a_stop(self) -> None:
        fps = 100.0
        mix = np.full(6400, -16.0)
        mix[3200:4800] = -10.0  # the second chorus is louder
        mix[4750:4800] = -50.0  # the beat before the drop goes quiet
        mix[4800:] = -10.0
        found = eventstreams.structure(self.TIMELINE, mix, fps)
        self.assertEqual([t for t, _ in found["stop"]], [47.5])

    def test_the_file_refuses_names_the_language_cannot_address(self) -> None:
        with self.assertRaises(ValueError):
            eventstreams.document(1.0, {"vocal.note": []}, {})
        made = eventstreams.document(
            2.0, {"kick": [[1.01, 0.5], [1.0, 0.9], [0.2, 0.3]]}, {"fps": 100}
        )
        self.assertEqual(made["events"]["kick"], [[0.2, 0.3], [1.0, 0.9]])
        self.assertEqual(made["version"], eventstreams.EVENTS_VERSION)


class TestDrumPieces(unittest.TestCase):
    """DrumSep's stems become events where each piece is loud in the kit."""

    def test_stem_hits_keep_peaks_in_audible_frames(self) -> None:
        fps = 100.0
        envelope = np.full(400, 0.01)
        for frame in (50, 150, 250, 350):
            envelope[frame] = 1.0
        mask = np.ones(400, dtype=bool)
        mask[300:] = False  # bleed: the piece is not playing here
        found = eventstreams.stem_hits(envelope, mask, fps)
        self.assertEqual([t for t, _ in found], [0.5, 1.5, 2.5])
        self.assertTrue(all(0 < s <= 1 for _, s in found))

    def test_the_file_records_its_separations(self) -> None:
        made = eventstreams.document(
            1.0,
            {"crash": [[0.5, 1.0]]},
            {},
            {"six": eventstreams.RICH_SIX, "drums": eventstreams.DRUMS},
        )
        self.assertEqual(made["version"], eventstreams.EVENTS_VERSION)
        self.assertEqual(made["separation"]["six"], "bs_roformer_sw")
        self.assertEqual(
            sorted(eventstreams.DRUM_PIECES.values()),
            ["crash", "hat", "kick", "ride", "snare", "tom"],
        )


class TestInstruments(unittest.TestCase):
    """Six-stem onsets and transcribed notes, kept only where the stem is
    really playing."""

    FPS = 100.0

    def test_bleed_far_under_the_mix_or_below_the_floor_is_not_audible(self) -> None:
        mix = np.full(4, -10.0)
        stem = np.array([-15.0, -40.0, -60.0, -20.0])
        self.assertEqual(
            eventstreams.audible(stem, mix).tolist(), [True, False, False, True]
        )
        # Quiet song: the stem is near the mix but under the absolute floor.
        self.assertFalse(eventstreams.audible(np.array([-55.0]), np.array([-52.0]))[0])

    def test_onsets_and_notes_outside_audible_frames_drop(self) -> None:
        mask = np.zeros(300, dtype=bool)
        mask[100:200] = True
        self.assertEqual(
            eventstreams.heard([[0.5, 1.0], [1.5, 0.8], [2.5, 0.9]], mask, self.FPS),
            [[1.5, 0.8]],
        )
        notes = [
            (0.5, 0.9, 40, 0.9),  # bleed before the guitar comes in
            (1.2, 1.5, 52, 0.8),
            (1.2, 1.5, 59, 0.6),  # same chord
            (1.6, 1.8, 55, 0.1),  # too quiet
        ]
        kept = eventstreams.heard_notes(notes, mask, self.FPS)
        self.assertEqual([n[2] for n in kept], [52, 59])
        # A chord is one event, at its loudest note.
        made = eventstreams.document(
            3.0, {"guitar_note": eventstreams.note_starts(kept)}, {}
        )
        self.assertEqual(made["events"]["guitar_note"], [[1.2, 0.8]])

    def test_pitch_follows_the_line_a_listener_hears(self) -> None:
        notes = [(0.0, 1.0, 60, 0.9), (0.5, 1.0, 67, 0.5), (0.5, 1.0, 36, 0.5)]
        top = eventstreams.pitch_track(notes, 2.0, self.FPS, lowest=False)
        bottom = eventstreams.pitch_track(notes, 2.0, self.FPS, lowest=True)
        scale = eventstreams.pitch_scale
        self.assertEqual(len(top), 200)
        self.assertEqual(top[10], scale(np.array([60.0]))[0])
        self.assertEqual(top[60], scale(np.array([67.0]))[0])
        self.assertEqual(bottom[60], scale(np.array([36.0]))[0])
        self.assertEqual(top[150], 0)  # silence
        # One range for every pitch signal, 0 kept for silence.
        self.assertEqual(
            scale(np.array([24.0, 96.0, 10.0, np.nan])).tolist(), [1, 255, 1, 0]
        )


if __name__ == "__main__":
    unittest.main()
