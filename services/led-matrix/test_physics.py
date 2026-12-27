"""Regression tests for the Physics mode scenes and rotation."""

import unittest

import numpy as np

from modes.base import HAState, PlaybackState, RenderContext
from modes.physics import (
    SCENES,
    PhysicsRenderer,
    SandScene,
)


def context(dt: float = 1 / 60, cycle: bool = False) -> RenderContext:
    return RenderContext(
        tick=0.0,
        dt=dt,
        ha_state=HAState(mode="Physics", cycle=cycle),
        spotify_state=PlaybackState(),
        spotify_art=None,
    )


SEED = 7


class PhysicsRotationTests(unittest.TestCase):
    def test_every_scene_renders_a_lit_frame(self) -> None:
        physics = PhysicsRenderer(randomize=False, seed=SEED)
        for index in range(physics.NUM_SCENES):
            physics.set_scene(index)
            frame = physics.render(context(), size=64)
            for _ in range(30):
                frame = physics.render(context(), size=64)
            self.assertEqual((frame.size, frame.mode), ((64, 64), "RGB"))
            self.assertGreater(int(np.asarray(frame).sum()), 0, SCENES[index].name)

    def test_rotation_advances_in_order_and_wraps(self) -> None:
        physics = PhysicsRenderer(randomize=False, seed=SEED)
        advance = context(dt=physics.PERIOD + 0.5, cycle=True)
        visited = []
        for _ in range(physics.NUM_SCENES):
            physics.render(advance)
            visited.append(physics.current_scene)
        self.assertEqual(visited, [*range(1, physics.NUM_SCENES), 0])

    def test_reentering_the_mode_restarts_the_scene(self) -> None:
        physics = PhysicsRenderer(randomize=False, seed=SEED)
        physics.set_scene(SCENES.index(SandScene))
        for _ in range(300):
            physics.render(context())
        self.assertGreater(int((physics.scene(SandScene).grid > 0).sum()), 50)
        physics.reset()
        physics.set_scene(SCENES.index(SandScene))
        physics.render(context())
        self.assertLess(int((physics.scene(SandScene).grid > 0).sum()), 10)


if __name__ == "__main__":
    unittest.main()
