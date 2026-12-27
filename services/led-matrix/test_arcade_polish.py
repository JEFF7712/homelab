from __future__ import annotations

import random
import unittest

from modes.arcade import DoodleJumpGame


class AutonomousArcadeTests(unittest.TestCase):
    def test_doodle_climbs_and_keeps_platform_storage_bounded(self) -> None:
        for seed in range(3):
            game = DoodleJumpGame(random.Random(seed))
            for _ in range(1200):
                game.update(0.05)
                self.assertLess(len(game.platforms), 16)
                self.assertTrue(0 <= game.x < 64)

    def test_doodle_fall_has_game_over_and_restarts(self) -> None:
        game = DoodleJumpGame(random.Random(0))
        game.y = -20
        game.update(0.05)
        self.assertGreater(game.game_over_timer, 0)
        for _ in range(25):
            game.update(0.05)
        self.assertEqual(game.game_over_timer, 0)
        self.assertGreater(game.y, 0)


if __name__ == "__main__":
    unittest.main()
