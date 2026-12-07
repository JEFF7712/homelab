"""Song-timeline sync and cue planning for shared Music Mode."""

from __future__ import annotations

import base64
import importlib
import random
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "home-assistant" / "custom_components" / "music_director"


def load(name: str) -> types.ModuleType:
    if "music_director" not in sys.modules:
        package = types.ModuleType("music_director")
        package.__path__ = [str(PACKAGE_DIR)]
        sys.modules["music_director"] = package
    return importlib.import_module(f"music_director.{name}")


sync = load("sync")
choreo = load("choreo")
sections = load("sections")
FPS = sync.ENVELOPE_FPS


def song_envelope(seconds: float, seed: int = 1) -> list[float]:
    """A song-like onset envelope: beat onsets with varying accents."""
    rng = random.Random(seed)
    frames = [0.0] * int(seconds * FPS)
    for beat in range(int(seconds * 2)):
        index = int(beat * 0.5 * FPS) + rng.randint(-1, 1)
        if 0 <= index < len(frames):
            frames[index] = rng.uniform(80, 255)
    for _ in range(int(seconds * 3)):
        frames[rng.randrange(len(frames))] = rng.uniform(10, 120)
    return frames


def live_from(envelope: list[float], start: float, seconds: float) -> list[float]:
    """What the director sees: the same onsets, scaled by LedFx's gain, noisy."""
    rng = random.Random(7)
    first = int(start * FPS)
    return [
        max(0.0, 0.004 * value + rng.gauss(0, 0.05))
        for value in envelope[first : first + int(seconds * FPS)]
    ]


class TestSync(unittest.TestCase):
    def test_finds_the_play_position_near_the_expected_one(self) -> None:
        envelope = song_envelope(180)
        live = live_from(envelope, 61.3, 12)
        found = sync.align(envelope, live, expected=58.0)
        assert found is not None
        self.assertAlmostEqual(found.song_time, 61.3, delta=1 / FPS)
        self.assertGreaterEqual(found.confidence, sync.MIN_CONFIDENCE)

    def test_a_resumed_song_is_found_anywhere(self) -> None:
        envelope = song_envelope(200, seed=3)
        live = live_from(envelope, 142.0, 12)
        found = sync.align(envelope, live, expected=3.0)
        assert found is not None
        self.assertAlmostEqual(found.song_time, 142.0, delta=1 / FPS)

    def test_another_song_or_silence_does_not_match(self) -> None:
        envelope = song_envelope(180, seed=1)
        other = live_from(song_envelope(180, seed=99), 40.0, 12)
        self.assertIsNone(sync.align(envelope, other, expected=40.0))
        self.assertIsNone(sync.align(envelope, [0.0] * 600, expected=40.0))

    def test_too_little_or_too_much_audio_is_not_aligned(self) -> None:
        envelope = song_envelope(120)
        self.assertIsNone(sync.align(envelope, live_from(envelope, 30, 5), 30))
        self.assertIsNone(sync.align(envelope, live_from(envelope, 30, 30), 30))

    def test_live_samples_become_onsets_at_the_envelope_rate(self) -> None:
        samples = [(10.0 + i / 60, 1.0 if i % 30 == 0 else 0.1) for i in range(600)]
        onsets = sync.live_onsets(samples, 10.0, 20.0)
        self.assertEqual(len(onsets), 10 * FPS)
        peaks = [i for i, v in enumerate(onsets) if v > 0.3]
        # A rise every half second; the first frame has nothing to rise from.
        self.assertEqual(len(peaks), 19)
        self.assertEqual(peaks[0], FPS // 2)
        self.assertTrue(all(v >= 0 for v in onsets))
        self.assertEqual(sync.live_onsets(samples, 10.0, 10.01), [])

    def test_envelope_decodes_from_the_service_format(self) -> None:
        encoded = base64.b64encode(bytes([0, 128, 255])).decode()
        self.assertEqual(sync.decode(encoded), [0.0, 128.0, 255.0])


TIMELINE = {
    "downbeats": [0.0, 2.0, 4.0, 8.0, 16.0, 30.0, 32.0, 46.0, 48.0, 64.0],
    "sections": [
        {"start": 0.0, "end": 8.0, "label": "intro"},
        {"start": 8.1, "end": 16.0, "label": "verse"},
        {"start": 16.0, "end": 32.0, "label": "verse"},
        {"start": 32.0, "end": 48.0, "label": "chorus"},
        {"start": 48.0, "end": 64.0, "label": "bridge"},
        {"start": 64.0, "end": 80.0, "label": "mystery"},
    ],
    "drops": [{"time": 32.0, "build_start": 30.0, "strength": 0.9}],
}


class TestPlan(unittest.TestCase):
    def test_sections_follow_labels_on_downbeats(self) -> None:
        cues = choreo.plan(TIMELINE, neon_sign=False)
        sections_only = [(c.time, c.section) for c in cues if c.kind == choreo.SECTION]
        self.assertEqual(
            sections_only,
            [
                (0.0, sections.QUIET),
                # 8.1 snaps onto the 8.0 downbeat; the second verse repeats.
                (8.0, sections.NORMAL),
                (48.0, sections.QUIET),
            ],
        )

    def test_drop_builds_a_bar_then_hits_loud_and_owns_the_chorus_start(self) -> None:
        cues = choreo.plan(TIMELINE, neon_sign=False)
        drops = [(c.time, c.kind, c.section) for c in cues if c.kind != choreo.SECTION]
        self.assertEqual(
            drops,
            [(30.0, choreo.BUILD, sections.QUIET), (32.0, choreo.DROP, sections.LOUD)],
        )
        self.assertNotIn(choreo.SIGN_OFF, [c.kind for c in cues])

    def test_neon_songs_darken_the_sign_for_the_build_and_relight_it_on_the_drop(
        self,
    ) -> None:
        cues = choreo.plan(TIMELINE, neon_sign=True)
        sign = [
            (c.time, c.kind)
            for c in cues
            if c.kind in (choreo.SIGN_OFF, choreo.SIGN_ON)
        ]
        self.assertEqual(sign, [(30.0, choreo.SIGN_OFF), (32.0, choreo.SIGN_ON)])

    def test_weak_drops_flash_without_a_build(self) -> None:
        timeline = {
            **TIMELINE,
            "drops": [{"time": 32.0, "build_start": 30.0, "strength": 0.25}],
        }
        kinds = [c.kind for c in choreo.plan(timeline, neon_sign=True)]
        self.assertNotIn(choreo.BUILD, kinds)
        self.assertNotIn(choreo.SIGN_OFF, kinds)
        self.assertIn(choreo.DROP, kinds)

    def test_barely_marked_drops_are_not_drops(self) -> None:
        # As in Get You: a fuller bar in a calm song, no flash and no build.
        timeline = {
            **TIMELINE,
            "drops": [{"time": 32.0, "build_start": 30.0, "strength": 0.02}],
        }
        cues = choreo.plan(timeline, neon_sign=True)
        self.assertFalse({choreo.DROP, choreo.BUILD} & {c.kind for c in cues})
        # The chorus that starts there keeps its own section cue.
        self.assertIn((32.0, choreo.SECTION), [(c.time, c.kind) for c in cues])

    def test_due_cues_and_the_section_when_joining_mid_song(self) -> None:
        cues = choreo.plan(TIMELINE, neon_sign=False)
        self.assertEqual([c.time for c in choreo.due(cues, 29.0, 32.0)], [30.0, 32.0])
        self.assertEqual(choreo.due(cues, 32.0, 40.0), [])
        self.assertEqual(choreo.section_at(cues, 31.0), sections.QUIET)
        self.assertEqual(choreo.section_at(cues, 40.0), sections.LOUD)
        self.assertEqual(choreo.section_at(cues, 12.0), sections.NORMAL)

    def test_empty_timeline_has_no_cues(self) -> None:
        self.assertEqual(choreo.plan({}, neon_sign=True), [])


def stems_of(**levels: list[int]) -> dict:
    return {
        "fps": 10,
        **{name: base64.b64encode(bytes(v)).decode() for name, v in levels.items()},
    }


class TestTimelineV2(unittest.TestCase):
    def test_a_break_goes_dark_and_the_next_section_hits_on_its_downbeat(self) -> None:
        timeline = {
            "downbeats": [0.0, 16.0, 24.0, 32.0],
            "sections": [
                {"start": 0.0, "end": 16.0, "label": "verse"},
                {"start": 16.0, "end": 24.0, "label": "break"},
                {"start": 24.1, "end": 32.0, "label": "chorus"},
            ],
        }
        cues = choreo.plan(timeline, neon_sign=False)
        self.assertEqual(
            [(c.time, c.kind, c.section, c.label) for c in cues],
            [
                (0.0, choreo.SECTION, sections.NORMAL, "verse"),
                (16.0, choreo.SECTION, sections.BLACKOUT, "break"),
                (24.0, choreo.HIT, sections.LOUD, "chorus"),
            ],
        )

    def test_section_cues_carry_their_label_for_colour(self) -> None:
        timeline = {
            "sections": [
                {"start": 0.0, "end": 8.0, "label": "inst"},
                {"start": 8.0, "end": 16.0, "label": "chorus"},
                {"start": 16.0, "end": 24.0, "label": "chorus"},
            ]
        }
        cues = choreo.plan(timeline, neon_sign=False)
        # Both loud, but the chorus gets its own colour: two cues, not three.
        self.assertEqual([c.label for c in cues], ["inst", "chorus"])

    def test_vocals_turn_on_and_off_with_a_dwell(self) -> None:
        # 10 fps: 12 s of singing, 12 s of instrumental, 2 s blip, singing.
        vocals = [200] * 120 + [5] * 120 + [200] * 20 + [5] * 2 + [200] * 100
        cues = choreo.vocal_cues(stems_of(vocals=vocals))
        self.assertEqual([c.on for c in cues], [True, False, True])
        self.assertEqual(cues[0].time, 0.0)
        self.assertTrue(12.0 < cues[1].time < 14.0)

    def test_instrumental_songs_get_no_vocal_cues(self) -> None:
        self.assertEqual(choreo.vocal_cues(stems_of(vocals=[3] * 300)), [])
        self.assertEqual(choreo.vocal_cues(None), [])

    def test_the_last_seconds_blend_into_the_next_song(self) -> None:
        cues = choreo.plan({"duration": 180.0}, neon_sign=False)
        self.assertEqual([(c.time, c.kind) for c in cues], [(172.0, choreo.BLEND)])
        self.assertEqual(choreo.plan({"duration": 20.0}, neon_sign=False), [])

    def test_strips_follow_their_stems_against_their_own_range(self) -> None:
        follower = choreo.Follower(
            {"stems": stems_of(bass=[200] * 100, vocals=[10] * 50 + [40] * 50)},
            neon_sign=False,
        )
        self.assertIsNone(follower.level(5.0, ["vocals"]))  # not aligned
        follower.origin = 0.0
        # Quiet vocals at their own peak read as full, under loud bass.
        self.assertAlmostEqual(follower.level(9.0, ["vocals"]), 1.0)
        self.assertLess(follower.level(3.0, ["vocals"]), 0.3)
        self.assertAlmostEqual(follower.level(9.0, ["bass"]), 1.0)
        self.assertIsNone(follower.level(9.0, ["drums"]))

    def test_joining_mid_song_restores_label_and_vocals(self) -> None:
        timeline = {
            "sections": [
                {"start": 0.0, "end": 10.0, "label": "verse"},
                {"start": 10.0, "end": 30.0, "label": "chorus"},
            ],
            "stems": stems_of(vocals=[200] * 300),
        }
        follower = choreo.Follower(timeline, neon_sign=False)
        follower.origin = 0.0
        joined = follower.step(15.0)
        self.assertEqual(
            (joined[0].section, joined[0].label), (sections.LOUD, "chorus")
        )
        self.assertEqual((joined[1].kind, joined[1].on), (choreo.VOCALS, True))


if __name__ == "__main__":
    unittest.main()
