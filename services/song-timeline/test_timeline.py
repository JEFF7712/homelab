from __future__ import annotations

import unittest

import timeline

BEAT = 0.5  # 120 BPM


def grid(count: int) -> tuple[list[float], list[float]]:
    beats = [round(i * BEAT, 3) for i in range(count)]
    return beats, beats[::4]


class TestDrops(unittest.TestCase):
    def test_low_band_jump_on_a_downbeat_is_a_drop_with_its_build_bar(self) -> None:
        beats, downbeats = grid(64)
        energy = [0.1] * 32 + [1.0] * 32
        drops = timeline.find_drops(beats, downbeats, energy)
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0].time, beats[32])
        # The build-up cue starts a bar earlier.
        self.assertEqual(drops[0].build_start, beats[28])
        self.assertEqual(drops[0].strength, 1.0)

    def test_steady_or_gradual_songs_have_no_drop(self) -> None:
        beats, downbeats = grid(64)
        self.assertEqual(timeline.find_drops(beats, downbeats, [0.5] * 64), [])
        ramp = [0.2 + i * 0.01 for i in range(64)]
        self.assertEqual(timeline.find_drops(beats, downbeats, ramp), [])

    def test_a_jump_off_the_downbeat_is_not_a_drop(self) -> None:
        beats, downbeats = grid(64)
        energy = [0.1] * 34 + [1.0] * 30
        drops = timeline.find_drops(beats, downbeats, energy)
        # The jump lands mid-bar; the next downbeat no longer follows a build.
        self.assertTrue(all(d.time != beats[34] for d in drops))

    def test_quiet_jumps_in_a_loud_song_are_ignored(self) -> None:
        beats, downbeats = grid(96)
        # Near-silence to soft (an intro) is a big ratio but not loud for the
        # song; the real drop later is.
        energy = [0.001] * 16 + [0.05] * 16 + [0.2] * 32 + [1.0] * 32
        drops = timeline.find_drops(beats, downbeats, energy)
        self.assertEqual([d.time for d in drops], [beats[64]])

    def test_drops_keep_their_spacing_and_the_strongest_wins(self) -> None:
        beats, downbeats = grid(80)
        # Two jumps 8 s apart: only one drop, the bigger one.
        energy = [0.1] * 24 + [0.4] * 16 + [0.05] * 8 + [1.0] * 32
        drops = timeline.find_drops(beats, downbeats, energy)
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0].time, beats[48])

    def test_energy_must_match_the_beats(self) -> None:
        beats, downbeats = grid(16)
        with self.assertRaises(ValueError):
            timeline.find_drops(beats, downbeats, [1.0] * 15)


class TestTimeline(unittest.TestCase):
    def test_build_keeps_known_sections_in_order(self) -> None:
        beats, downbeats = grid(64)
        result = timeline.build(
            path="Artist/Album/01 Song.flac",
            duration=32.0,
            bpm=119.6,
            beats=beats,
            downbeats=downbeats,
            segments=[
                timeline.Section(16.0, 32.0, "chorus"),
                timeline.Section(0.0, 16.0, "verse"),
                timeline.Section(5.0, 5.0, "inst"),
                timeline.Section(20.0, 21.0, "mystery"),
            ],
            beat_energy=[0.1] * 32 + [1.0] * 32,
            onsets=[0.0, 1.0, 2.0],
        )
        self.assertEqual(result["version"], timeline.SCHEMA_VERSION)
        self.assertEqual(result["bpm"], 120)
        self.assertEqual([s["label"] for s in result["sections"]], ["verse", "chorus"])
        self.assertEqual([d["time"] for d in result["drops"]], [16.0])
        self.assertEqual(result["envelope"]["fps"], timeline.ENVELOPE_FPS)

    def test_envelope_round_trips_scaled_to_bytes(self) -> None:
        onsets = [0.0] * 98 + [1.0, 4.0]
        decoded = timeline.decode_envelope(timeline.encode_envelope(onsets))
        self.assertEqual(len(decoded), 100)
        self.assertEqual(decoded[-2], 255)  # the 99th percentile is full scale
        self.assertEqual(decoded[-1], 255)  # louder outliers clip
        self.assertEqual(decoded[0], 0)
        self.assertEqual(
            timeline.decode_envelope(timeline.encode_envelope([0.0] * 4)), [0] * 4
        )


if __name__ == "__main__":
    unittest.main()
