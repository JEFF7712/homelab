"""When the laptop streamer may hold the matrix."""

import unittest

from laptop_streamer import (
    MATRIX_MUSIC_ENTITY,
    MATRIX_POWER_ENTITY,
    matrix_is_ours,
)


def states(power: str | None, music: str | None) -> dict[str, str | None]:
    return {MATRIX_POWER_ENTITY: power, MATRIX_MUSIC_ENTITY: music}


class MatrixIsOursTests(unittest.TestCase):
    def test_powered_and_in_music_mode_holds_the_matrix(self) -> None:
        self.assertTrue(matrix_is_ours(states("on", "on")))

    def test_power_off_or_matrix_out_of_music_mode_hands_it_back(self) -> None:
        # Power off, the matrix toggle off, Spotify Vinyl or Music Mode off
        # all release the matrix to the cluster's own modes.
        self.assertFalse(matrix_is_ours(states("off", "on")))
        self.assertFalse(matrix_is_ours(states("on", "off")))
        self.assertFalse(matrix_is_ours(states("off", "off")))

    def test_unknown_state_keeps_what_the_streamer_does(self) -> None:
        self.assertIsNone(matrix_is_ours({}))
        self.assertIsNone(matrix_is_ours(states("on", None)))
        self.assertIsNone(matrix_is_ours(states("unavailable", "on")))


if __name__ == "__main__":
    unittest.main()
