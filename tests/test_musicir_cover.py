"""The song document's cover colours follow the room lights' palette rules."""

from __future__ import annotations

import itertools
import unittest
from pathlib import Path
from unittest import mock

from scripts.musicir import cover

PURPLE = (120, 40, 170)
PINK = (225, 70, 160)
ORANGE = (240, 110, 40)
BLUE = (30, 110, 220)
GREY = (128, 128, 128)
SKIN = (205, 160, 130)


def tiles(*parts: tuple[tuple[int, int, int], int]) -> list[tuple[int, int, int]]:
    return [colour for colour, count in parts for _ in range(count)]


class CoverColoursTest(unittest.TestCase):
    def test_one_colour_cover_gives_one_colour_in_shades(self) -> None:
        info = cover.describe(tiles((BLUE, 1800), (GREY, 504)))
        self.assertEqual(info["kind"], "one")
        self.assertEqual(len(info["colours"]), 1)
        self.assertIn("blue", info["colours"][0]["name"])
        self.assertEqual(len(info["colours"][0]["shades"]), 3)

    def test_colourful_cover_gives_each_of_its_colours(self) -> None:
        info = cover.describe(
            tiles((PURPLE, 800), (PINK, 700), (ORANGE, 500), (GREY, 304))
        )
        self.assertEqual(info["kind"], "several")
        self.assertEqual(len(info["colours"]), 3)
        hues = sorted(c["hue"] for c in info["colours"])
        self.assertTrue(all(b - a > 20 for a, b in itertools.pairwise(hues)))
        shares = [c["share"] for c in info["colours"]]
        self.assertEqual(shares, sorted(shares, reverse=True))

    def test_grey_portrait_has_no_colour_but_notes_its_skin(self) -> None:
        info = cover.describe(tiles((GREY, 1300), (SKIN, 1000)))
        self.assertEqual(info["kind"], "none")
        self.assertGreaterEqual(info["warm"], cover.WARM_NOTE)
        with mock.patch.object(
            cover, "decode", return_value=tiles((GREY, 1300), (SKIN, 1000))
        ):
            text = "\n".join(cover.lines(Path("cover.jpg")))
        self.assertIn("nearly monochrome", text)
        self.assertIn("not faces", text)

    def test_document_says_when_covers_cannot_be_decoded(self) -> None:
        with mock.patch.object(cover.shutil, "which", return_value=None):
            self.assertIn("ffmpeg is unavailable", cover.lines(Path("cover.jpg"))[0])


if __name__ == "__main__":
    unittest.main()
