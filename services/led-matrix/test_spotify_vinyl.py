"""Regression tests for the Spotify vinyl disc renderer."""

import unittest

from PIL import Image, ImageDraw

from modes.base import HAState, PlaybackState, RenderContext
from modes.spotify_vinyl import SpotifyVinylRenderer
from spotify_matrix_streamer import render_record


def muted_art(size: int = 128) -> Image.Image:
    img = Image.new("RGB", (size, size), (110, 100, 92))
    draw = ImageDraw.Draw(img)
    draw.ellipse((10, 10, 90, 90), fill=(150, 110, 95))
    draw.ellipse((50, 50, 120, 120), fill=(95, 130, 140))
    draw.rectangle((0, size - 24, size, size), fill=(70, 66, 72))
    return img


def playing_context(art: Image.Image | None) -> RenderContext:
    return RenderContext(
        tick=0.0,
        dt=0.05,
        ha_state=HAState(),
        spotify_state=PlaybackState(available=True, playing=True),
        spotify_art=art,
    )


class SpotifyVinylTests(unittest.TestCase):
    def test_legacy_render_record_matches_renderer(self) -> None:
        art = muted_art()
        renderer = SpotifyVinylRenderer()
        self.assertEqual(
            render_record(art, 13.0).tobytes(),
            renderer._render_record(art, 13.0).tobytes(),
        )

    def test_idle_disc_renders_without_art(self) -> None:
        frame = SpotifyVinylRenderer().render(playing_context(None), size=64)
        self.assertEqual(frame.size, (64, 64))
        self.assertEqual(frame.mode, "RGB")

    def test_prepared_disc_art_is_cached_across_rotations(self) -> None:
        art = muted_art()
        renderer = SpotifyVinylRenderer()
        ctx = playing_context(art)
        renderer.render(ctx, size=64)
        self.assertEqual(len(renderer._fitted_cache), 1)
        cached_prepared = renderer._fitted_cache[0][2]
        for _ in range(5):
            renderer.render(ctx, size=64)
        self.assertEqual(len(renderer._fitted_cache), 1)
        self.assertIs(renderer._fitted_cache[0][2], cached_prepared)


if __name__ == "__main__":
    unittest.main()
