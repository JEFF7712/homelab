"""Per-section instrumentation from event streams, on the synthetic song of
test_musicir_layers (120 BPM, 4/4, two-second bars)."""

import base64
import unittest

import numpy as np

from scripts.musicir import instruments, layers
from tests.test_musicir_layers import song

FPS = 100


def signal(values: np.ndarray) -> str:
    return base64.b64encode(values.astype(np.uint8).tobytes()).decode()


def pitch(number: float) -> int:
    low, high = instruments.PITCH_RANGE
    return round(1 + (number - low) / (high - low) * 254)


class TestInstruments(unittest.TestCase):
    def setUp(self) -> None:
        timeline, features = song()
        self.grid = layers.grid(timeline)
        self.sections = layers.sections(timeline, self.grid, features)
        frames = int(timeline["duration"] * FPS)
        bass = np.zeros(frames)
        bass[: 16 * FPS] = pitch(28)  # E1 held through the first verse
        pad = np.zeros(frames)
        self.service = {
            "version": 2,
            "events": {
                # Kick on 1 and 3, snare on 2 and 4, hats on every 8th.
                "kick": [[t, 1.0] for t in np.arange(0, 64, 1.0)],
                "snare": [[t, 1.0] for t in np.arange(0.5, 64, 1.0)],
                "hat": [[t, 0.5] for t in np.arange(0, 64, 0.25)],
                "bass_note": [[t, 0.8] for t in np.arange(0, 16, 2.0)],
                # Guitar only in the first chorus, on 1, 1& and 3a.
                "guitar": [
                    [bar + offset, 0.7]
                    for bar in np.arange(16, 32, 2.0)
                    for offset in (0.0, 0.25, 1.375)
                ],
            },
            "signals": {
                "fps": FPS,
                "bass.pitch": signal(bass),
                "guitar.pitch": signal(pad),
            },
        }

    def describe(self, index: int) -> list[str]:
        return instruments.describe(self.sections[index], self.grid, self.service)

    def test_drum_patterns_get_their_names(self) -> None:
        parts = self.describe(0)
        self.assertIn("kick 1 and 3", parts)
        self.assertIn("snare 2 and 4", parts)
        self.assertIn("hats 8ths", parts)

    def test_a_held_bass_is_sustained_with_its_note(self) -> None:
        self.assertIn("bass sustained, E1", self.describe(0))

    def test_parts_appear_only_where_they_play(self) -> None:
        self.assertFalse(any(p.startswith("guitar") for p in self.describe(0)))
        self.assertIn("guitar 1, 1&, 3a", self.describe(1))
        self.assertFalse(any(p.startswith("bass") for p in self.describe(1)))

    def test_slot_names(self) -> None:
        self.assertEqual(
            [instruments.slot_name(s) for s in (0, 1, 2, 3, 4)],
            ["1", "1e", "1&", "1a", "2"],
        )
        self.assertEqual(instruments.note_name(60), "C4")


if __name__ == "__main__":
    unittest.main()
