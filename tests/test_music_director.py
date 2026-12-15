"""Tests for the music_director palette, effect rules and metadata merging.

The package __init__ and director need Home Assistant, so a stub package
exposes only the pure modules.
"""

from __future__ import annotations

import asyncio
import importlib
import itertools
import json
import re
import sys
import types
import unittest
from pathlib import Path

import yaml

from scripts.home_assistant.canonical import DuplicateKeySafeLoader

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "home-assistant" / "custom_components" / "music_director"


def load(name: str) -> types.ModuleType:
    if "music_director" not in sys.modules:
        package = types.ModuleType("music_director")
        package.__path__ = [str(PACKAGE_DIR)]
        sys.modules["music_director"] = package
    return importlib.import_module(f"music_director.{name}")


palette = load("palette")
rules = load("rules")
metadata = load("metadata")
pins = load("pins")
sections = load("sections")
trackcache = load("trackcache")
choreo = load("choreo")

CSS_GRADIENT = re.compile(
    r"^linear-gradient\(90deg(, rgb\(\d{1,3}, \d{1,3}, \d{1,3}\) \d{1,3}%)+\)$"
)


def cover(*parts: tuple[tuple[int, int, int], int]) -> list[tuple[int, int, int]]:
    pixels: list[tuple[int, int, int]] = []
    for colour, count in parts:
        pixels.extend([colour] * count)
    return pixels


def hue_of(rgb: tuple[int, int, int]) -> float:
    lab = palette.rgb_to_oklab(rgb)
    return palette._hue(lab)


class TestPalette(unittest.TestCase):
    def test_vivid_minority_beats_dominant_neutral_background(self) -> None:
        # Mostly beige background with a red subject: the red must win.
        result = palette.extract_palette(
            cover(((222, 210, 190), 1800), ((200, 30, 40), 500))
        )
        assert result is not None
        self.assertEqual(result.source, "cover")
        self.assertLess(palette.hue_distance(result.hue, hue_of((200, 30, 40))), 10)

    def test_grey_and_black_covers_have_no_palette(self) -> None:
        self.assertIsNone(
            palette.extract_palette(cover(((10, 10, 10), 1500), ((128, 128, 128), 800)))
        )
        self.assertIsNone(palette.extract_palette([]))

    def test_spread_follows_the_cover(self) -> None:
        # Shades of one blue: no spread.
        single = palette.extract_palette(
            cover(((20, 60, 200), 1200), ((40, 80, 220), 900), ((0, 0, 0), 600))
        )
        assert single is not None
        self.assertEqual((single.related, single.spread), ((), 0.0))
        # A dominant colour with a small patch of another is still one colour.
        mostly = palette.extract_palette(
            cover(((220, 30, 40), 1600), ((20, 60, 200), 150), ((0, 0, 0), 600))
        )
        assert mostly is not None
        self.assertEqual((mostly.related, mostly.spread), ((), 0.0))
        # Blue and purple: the lights take both.
        related = palette.extract_palette(
            cover(((20, 60, 200), 1200), ((140, 40, 200), 900))
        )
        assert related is not None
        self.assertEqual(len(related.related), 1)
        self.assertLessEqual(
            palette.hue_distance(related.hue, related.related[0]),
            palette.RELATED_HUE_WIDTH,
        )
        # Blue and orange: unrelated, so the default spread.
        mixed = palette.extract_palette(
            cover(((20, 60, 200), 1200), ((240, 160, 20), 900))
        )
        assert mixed is not None
        self.assertEqual(mixed.related, ())
        self.assertEqual(mixed.spread, palette.DEFAULT_SPREAD)
        self.assertEqual(palette.vibe_palette(("Rap",)).spread, palette.DEFAULT_SPREAD)

    def test_red_lettering_with_dark_drips_is_a_red_cover(self) -> None:
        # Like Whole Lotta Red: black and white with bright red lettering and
        # dark red drips; the drips must not drag the red into brown.
        drips = cover(
            ((255, 255, 255), 1080),
            ((0, 0, 0), 760),
            ((200, 25, 30), 75),
            ((70, 30, 28), 120),
            ((60, 60, 60), 270),
        )
        result = palette.extract_palette(drips)
        assert result is not None
        self.assertLess(palette.hue_distance(result.hue, hue_of((200, 25, 30))), 10)
        self.assertEqual((result.related, result.spread), ((), 0.0))
        for rgb in palette.area_colors(palette.with_intensity(result, 0.9), 5):
            r, g, b = rgb
            self.assertGreater(r, 230, rgb)
            self.assertLess(max(g, b), 80, rgb)

    def test_intense_tracks_show_one_colour(self) -> None:
        for base in (
            palette.Palette(hue=250.0, chroma=0.15, source="cover", related=(300.0,)),
            palette.Palette(hue=250.0, chroma=0.15, source="cover", spread=10.0),
            palette.vibe_palette(("Rap",), energy=0.9, valence=0.9),
        ):
            intense = palette.with_intensity(base, 1.0)
            hues = {round(hue_of(c)) for c in palette.area_colors(intense, 5)}
            self.assertLessEqual(max(hues) - min(hues), 3, base)
            calm = palette.with_intensity(base, 0.1)
            hues = [hue_of(c) for c in palette.area_colors(calm, 5)]
            self.assertGreater(max(hues) - min(hues), 8, base)

    def test_extraction_is_deterministic(self) -> None:
        pixels = cover(((30, 140, 90), 900), ((240, 120, 40), 700), ((15, 15, 30), 700))
        self.assertEqual(
            palette.extract_palette(pixels), palette.extract_palette(pixels)
        )

    def test_vibe_fallback_uses_the_primary_genre(self) -> None:
        self.assertEqual(palette.vibe_palette(("Rap", "Hip Hop")).source, "vibe")
        rnb = palette.vibe_palette(("R&B",))
        rock = palette.vibe_palette(("Rock",))
        self.assertNotEqual(rnb.hue, rock.hue)
        self.assertEqual(palette.vibe_palette().source, "default")
        self.assertEqual(palette.vibe_palette(("polka",)).hue, palette.DEFAULT_HUE)
        # Audio features alone are enough to call it a vibe.
        self.assertEqual(palette.vibe_palette(energy=0.8).source, "vibe")

    def test_intense_vibe_follows_mood_and_energy(self) -> None:
        happy = palette.vibe_palette(("Rap",), energy=0.9, valence=0.9, intensity=1.0)
        sad = palette.vibe_palette(("Rap",), energy=0.2, valence=0.1, intensity=1.0)
        # Happy sits toward deep red, sad toward deep blue (Palmer et al. 2013).
        self.assertLess(
            palette.hue_distance(happy.hue, palette.RED_HUE),
            palette.hue_distance(sad.hue, palette.RED_HUE),
        )
        self.assertLess(
            palette.hue_distance(sad.hue, palette.BLUE_HUE),
            palette.hue_distance(happy.hue, palette.BLUE_HUE),
        )
        # Synthpop is synth (deep blue), not pop.
        self.assertEqual(
            palette.genre_hue(("Synthpop",)), palette.genre_hue(("New Wave",))
        )
        self.assertGreater(happy.chroma, sad.chroma)
        self.assertGreater(happy.lift, sad.lift)
        # Tempo stands in for energy when ReccoBeats has no features.
        self.assertGreater(
            palette.vibe_palette(("R&B",), tempo=1.0).chroma,
            palette.vibe_palette(("R&B",), tempo=0.0).chroma,
        )

    def test_intense_vibe_is_red_or_blue_not_magenta(self) -> None:
        # Intense rap in the vibe fallback used to land on the magenta
        # between deep blue and red.
        for valence in (0.2, 0.4, 0.5, 0.6, 0.8):
            intense = palette.vibe_palette(
                ("Rap",), energy=0.85, valence=valence, intensity=1.0
            )
            nearest = min(
                palette.hue_distance(intense.hue, palette.RED_HUE),
                palette.hue_distance(intense.hue, palette.BLUE_HUE),
            )
            self.assertLess(nearest, 1, (valence, intense.hue))
        # Medium tracks move part way; calm ones keep their hue.
        calm = palette.vibe_palette(("Rap",), valence=0.6, intensity=0.2)
        self.assertEqual(calm.hue, palette.polarize(calm.hue, 0.2))

    def test_calm_vibe_keeps_the_genre_colour(self) -> None:
        # Calm R&B stays warm orange whatever the mood; rap's genre hue is red.
        orange = palette.NAMED_HUES["orange"]
        for valence in (0.1, 0.5, 0.9):
            calm = palette.vibe_palette(("R&B",), valence=valence, intensity=0.1)
            self.assertLess(palette.hue_distance(calm.hue, orange), 25, valence)
        self.assertLess(
            palette.hue_distance(
                palette.genre_hue(("Rap",)) or 0.0, palette.NAMED_HUES["red"]
            ),
            15,
        )

    def test_skin_tones_lose_to_a_smaller_clean_colour(self) -> None:
        # A portrait: mostly skin and a dark brown background, with a teal shirt.
        portrait = cover(
            ((224, 172, 125), 1100), ((70, 45, 30), 800), ((0, 150, 160), 400)
        )
        result = palette.extract_palette(portrait)
        assert result is not None
        self.assertLess(palette.hue_distance(result.hue, hue_of((0, 150, 160))), 15)

    def test_only_muddy_colours_means_no_cover_palette(self) -> None:
        skin_and_olive = cover(
            ((224, 172, 125), 1200), ((95, 90, 30), 700), ((60, 40, 25), 400)
        )
        self.assertIsNone(palette.extract_palette(skin_and_olive))
        # A genuinely vivid orange is not mistaken for skin.
        orange = palette.extract_palette(cover(((255, 120, 0), 1500), ((0, 0, 0), 800)))
        assert orange is not None
        self.assertEqual(orange.source, "cover")

    def test_yellows_and_oranges_never_render_mustard_olive_or_brown(self) -> None:
        for hue in range(45, 151, 5):
            base = palette.Palette(hue=float(hue), chroma=0.15, source="cover")
            colours = [*palette.area_colors(base, 5), *palette.triad(base)]
            for rgb in colours:
                lightness, _, _ = palette.rgb_to_oklab(rgb)
                out_hue = hue_of(rgb)
                brown = 30 <= out_hue <= 90 and lightness < 0.55
                olive = 90 < out_hue <= 125 and lightness < 0.72
                self.assertFalse(brown or olive, (hue, rgb))

    def test_area_shades_are_distinct_valid_and_near_the_primary(self) -> None:
        base = palette.Palette(hue=160.0, chroma=0.15, source="cover", spread=10.0)
        colours = palette.area_colors(base, 6)
        self.assertEqual(len(colours), 6)
        self.assertEqual(len(set(colours)), 6)
        for colour in colours:
            self.assertTrue(all(0 <= channel <= 255 for channel in colour))
            self.assertLess(palette.hue_distance(hue_of(colour), 160.0), 40)

    def test_intense_output_avoids_orange_and_yellow(self) -> None:
        for hue in range(0, 360, 5):
            base = palette.Palette(
                hue=float(hue),
                chroma=0.15,
                source="cover",
                intensity=1.0,
            )
            for rgb in (*palette.area_colors(base, 5), *palette.triad(base)):
                out = hue_of(rgb)
                self.assertFalse(52 <= out <= 100, (hue, rgb, round(out)))

    def test_calm_output_stays_true_to_the_cover(self) -> None:
        # An orange cover on a calm track stays orange, and a muted one
        # stays less saturated than the same cover on an intense track.
        orange = palette.Palette(hue=55.0, chroma=0.15, source="cover", intensity=0.1)
        for rgb in palette.area_colors(orange, 5):
            self.assertLess(palette.hue_distance(hue_of(rgb), 55.0), 30, rgb)
        muted = palette.Palette(hue=200.0, chroma=0.06, source="cover", intensity=0.1)
        intense = palette.with_intensity(muted, 1.0)

        def chroma(p: palette.Palette) -> float:
            return palette._chroma(palette.rgb_to_oklab(palette.area_colors(p, 1)[0]))

        self.assertLess(chroma(muted), chroma(intense))

    def test_calm_yellow_leans_orange_but_chosen_amber_stays(self) -> None:
        yellow = palette.Palette(hue=95.0, chroma=0.15, source="cover", intensity=0.1)
        for rgb in palette.area_colors(yellow, 5):
            self.assertFalse(85 <= hue_of(rgb) <= 110, rgb)
        amber = palette.named_palette("amber")
        assert amber is not None
        self.assertLess(
            palette.hue_distance(hue_of(palette.area_colors(amber, 1)[0]), 72.0), 15
        )

    def test_spread_label_explains_the_lights(self) -> None:
        def label(**kwargs: object) -> str:
            return palette.spread_label(
                palette.Palette(hue=20.0, chroma=0.15, source="cover", **kwargs)
            )

        self.assertEqual(label(intensity=0.2), "one colour")
        self.assertEqual(label(related=(60.0,), intensity=0.2), "the cover's colours")
        self.assertEqual(label(spread=10.0, intensity=0.2), "±10° around one colour")
        self.assertEqual(
            label(spread=10.0, intensity=0.9), "one sharp colour (intense)"
        )
        self.assertEqual(
            palette.spread_label(palette.chosen_palette((255, 0, 0))),
            "one chosen colour",
        )

    def test_wheel_colours_keep_their_hue(self) -> None:
        for rgb in (
            (255, 0, 0),
            (255, 140, 0),
            (0, 80, 255),
            (180, 0, 255),
            (0, 200, 120),
        ):
            chosen = palette.chosen_palette(rgb)
            self.assertEqual(chosen.source, "manual")
            for out in palette.area_colors(chosen, 5):
                self.assertLess(
                    palette.hue_distance(hue_of(out), hue_of(rgb)), 8, (rgb, out)
                )

    def test_hex_override_colours_keep_their_hue(self) -> None:
        light_blue = palette.named_palette("#00DDFF", "override")
        assert light_blue is not None
        self.assertEqual(light_blue.source, "override")
        # A hex override is shown exactly, on bulbs and strip alike.
        self.assertEqual(set(palette.area_colors(light_blue, 5)), {(0, 221, 255)})
        self.assertEqual(palette.solid_colour(light_blue), (0, 221, 255))
        self.assertEqual(
            set(re.findall(r"rgb\([^)]*\)", palette.gradient(light_blue))),
            {"rgb(0, 221, 255)"},
        )
        self.assertIsNone(palette.hex_rgb("#00DDF"))
        self.assertIsNone(palette.named_palette("#zzzzzz"))

    def test_named_colours_keep_their_hue(self) -> None:
        for name, hue in palette.NAMED_HUES.items():
            named = palette.named_palette(name.title())
            assert named is not None
            self.assertEqual(named.source, "manual")
            for rgb in palette.area_colors(named, 5):
                self.assertLess(palette.hue_distance(hue_of(rgb), hue), 25, (name, rgb))
        self.assertIsNone(palette.named_palette("Auto"))
        self.assertEqual(palette.named_palette("deep_blue").hue, 262.0)

    def test_muted_tint_across_a_dark_cover_counts_as_its_colour(self) -> None:
        # Like Dawn FM: black with several muted navy-to-slate blues.
        tinted = cover(
            ((0, 0, 0), 900),
            ((22, 30, 44), 500),
            ((38, 50, 70), 320),
            ((60, 74, 96), 260),
            ((88, 102, 124), 200),
        )
        result = palette.extract_palette(tinted)
        assert result is not None
        self.assertLess(palette.hue_distance(result.hue, palette.BLUE_HUE), 35)

    def test_related_cover_hues_reach_some_areas(self) -> None:
        base = palette.Palette(
            hue=250.0, chroma=0.15, source="cover", related=(300.0,), intensity=0.1
        )
        hues = [hue_of(c) for c in palette.area_colors(base, 6)]
        self.assertTrue(any(palette.hue_distance(h, 300.0) < 15 for h in hues))
        self.assertTrue(any(palette.hue_distance(h, 250.0) < 15 for h in hues))

    def test_out_of_gamut_requests_are_clamped(self) -> None:
        for hue in range(0, 360, 15):
            rgb = palette.oklch_to_rgb(0.7, 0.4, float(hue))
            self.assertTrue(all(0 <= c <= 255 for c in rgb))

    def test_gradient_matches_ledfx_format(self) -> None:
        base = palette.Palette(hue=200.0, chroma=0.1, source="genre")
        self.assertRegex(palette.gradient(base), CSS_GRADIENT)
        self.assertEqual(palette.to_hex((255, 0, 16)), "#ff0010")


class TestRules(unittest.TestCase):
    def test_primary_genre_decides_the_family(self) -> None:
        self.assertEqual(
            rules.classify(rules.Features(genres=("Rap", "Hip Hop"))), "bass"
        )
        self.assertEqual(
            rules.classify(rules.Features(genres=("Electro", "Rap"))), "drive"
        )
        self.assertEqual(rules.classify(rules.Features(genres=("R&B",))), "smooth")
        self.assertEqual(rules.classify(rules.Features(genres=("indie rock",))), "rock")
        self.assertEqual(rules.classify(rules.Features(genres=("ambient",))), "calm")
        self.assertEqual(rules.classify(rules.Features()), "default")

    def test_audio_features_refine_the_genre(self) -> None:
        quiet = rules.Features(genres=("Rap",), energy=0.2)
        self.assertEqual(rules.classify(quiet), "calm")
        mellow_rap = rules.Features(genres=("Rap",), energy=0.45)
        self.assertEqual(rules.classify(mellow_rap), "smooth")
        club = rules.Features(genres=("Pop",), energy=0.85, bpm=124, danceability=0.8)
        self.assertEqual(rules.classify(club), "drive")
        unplugged = rules.Features(genres=("Rock",), energy=0.45, acousticness=0.9)
        self.assertEqual(rules.classify(unplugged), "calm")
        loud_unknown = rules.Features(energy=0.9)
        self.assertEqual(rules.classify(loud_unknown), "drive")

    def test_rnb_always_melts(self) -> None:
        features = rules.Features(genres=("rnb", "soul"), energy=0.46)
        family = rules.classify(features)
        self.assertEqual(family, "smooth")
        for key in ("a", "b", "Amaria\nLying To You\nAll For You"):
            self.assertEqual(rules.choose_effect(family, key, "melt"), "melt")

    def test_effect_choice_is_stable_and_avoids_repeats(self) -> None:
        first = rules.choose_effect("bass", "artist\ntitle\nalbum", None)
        self.assertEqual(
            first, rules.choose_effect("bass", "artist\ntitle\nalbum", None)
        )
        self.assertIn(first, rules.FAMILIES["bass"])
        self.assertNotEqual(
            first, rules.choose_effect("bass", "artist\ntitle\nalbum", first)
        )
        self.assertEqual(rules.choose_effect("default", "x", "energy"), "energy")

    def test_every_family_effect_has_a_colour_mapping(self) -> None:
        base = palette.Palette(hue=120.0, chroma=0.12, source="cover")
        for effects in rules.FAMILIES.values():
            for effect in effects:
                config = rules.effect_config(effect, base)
                if effect in rules.GRADIENT_EFFECTS:
                    self.assertRegex(config["gradient"], CSS_GRADIENT)
                else:
                    self.assertEqual(
                        set(config), {"color_lows", "color_mids", "color_high"}
                    )
        self.assertIn("sparks_color", rules.effect_config("power", base))
        with self.assertRaises(ValueError):
            rules.effect_config("fire", base)


class TestGraduation(unittest.TestCase):
    def test_purple_and_pink_stay_separate_cover_colours(self) -> None:
        # Like Graduation: a purple sky with pink, which used to merge into
        # one magenta.
        sky = cover(
            ((150, 70, 170), 650), ((215, 85, 150), 650), ((250, 245, 230), 400)
        )
        result = palette.extract_palette(sky)
        assert result is not None
        hues = {round(result.hue), *(round(h) for h in result.related)}
        self.assertTrue(any(300 <= h <= 330 for h in hues), hues)
        self.assertTrue(any(335 <= h <= 360 for h in hues), hues)

    def test_calm_bulbs_are_never_pastel(self) -> None:
        for hue in range(0, 360, 15):
            muted = palette.Palette(
                hue=float(hue), chroma=0.08, source="cover", intensity=0.1
            )
            for rgb in palette.area_colors(muted, 5):
                r, g, b = (c / 255 for c in rgb)
                saturation = (max(r, g, b) - min(r, g, b)) / max(r, g, b)
                self.assertGreater(saturation, 0.45, (hue, rgb))

    def test_mellow_rap_still_rates_fairly_intense(self) -> None:
        # I Wonder: rap at energy 0.47 plays a smooth effect but is not calm.
        features = rules.Features(genres=("Rap", "Hip Hop"), energy=0.47)
        family = rules.classify(features)
        self.assertEqual(family, "smooth")
        self.assertGreater(rules.intensity(features, family), 0.55)
        rnb = rules.Features(genres=("R&B",), energy=0.47)
        self.assertLess(rules.intensity(rnb, rules.classify(rnb)), 0.45)


class TestLedNative(unittest.TestCase):
    """Bulbs take hue and saturation and set brightness themselves, so what
    is sent must already be full value and saturated, or bulbs show paler
    than the dashboard."""

    def saturation_value(self, rgb: tuple[int, int, int]) -> tuple[float, float]:
        r, g, b = (c / 255 for c in rgb)
        top = max(r, g, b)
        return ((top - min(r, g, b)) / top if top else 0.0), top

    def test_every_light_colour_is_full_value_and_saturated(self) -> None:
        for hue in range(0, 360, 15):
            for chroma, level in ((0.05, 0.1), (0.15, 0.5), (0.2, 1.0)):
                base = palette.Palette(
                    hue=float(hue), chroma=chroma, source="cover", intensity=level
                )
                floor = 0.995 if level >= 0.8 else palette.LED_MIN_SATURATION - 0.01
                for rgb in (*palette.area_colors(base, 5), *palette.triad(base)):
                    s, v = self.saturation_value(rgb)
                    self.assertGreaterEqual(v, 0.99, (hue, level, rgb))
                    self.assertGreaterEqual(s, floor, (hue, level, rgb))

    def test_picked_colours_are_sent_exactly(self) -> None:
        for rgb in ((0, 0, 255), (255, 128, 0), (120, 40, 200)):
            chosen = palette.chosen_palette(rgb)
            self.assertEqual(set(palette.area_colors(chosen, 5)), {rgb})
            self.assertEqual(palette.solid_colour(chosen), rgb)


class TestStripColours(unittest.TestCase):
    def test_strip_gradient_is_saturated_and_slight(self) -> None:
        # Whites and pastels look poor on the strip: every gradient stop and
        # three-colour slot stays saturated, within a few degrees of the
        # primary, even for muted calm covers with spread.
        for hue in range(0, 360, 15):
            for base in (
                palette.Palette(
                    hue=float(hue), chroma=0.05, source="cover", intensity=0.1
                ),
                palette.Palette(
                    hue=float(hue),
                    chroma=0.12,
                    source="cover",
                    related=((hue + 50) % 360.0,),
                    intensity=0.1,
                ),
            ):
                stops = [
                    tuple(int(v) for v in m)
                    for m in re.findall(
                        r"rgb\((\d+), (\d+), (\d+)\)", palette.gradient(base)
                    )
                ]
                colours = (*stops, *palette.triad(base))
                for rgb in colours:
                    r, g, b = (c / 255 for c in rgb)
                    saturation = (max(r, g, b) - min(r, g, b)) / max(r, g, b)
                    self.assertGreater(saturation, 0.45, (hue, rgb))
                hues = [hue_of(rgb) for rgb in colours]
                span = max(palette.hue_distance(a, b) for a in hues for b in hues)
                self.assertLessEqual(
                    span, 2 * palette.STRIP_HUE_SPREAD + 6, (hue, colours)
                )

    def test_matrix_gradient_is_a_slight_sweep_even_for_one_colour(self) -> None:
        def stops(gradient: str) -> list[tuple[int, int, int]]:
            self.assertRegex(gradient, CSS_GRADIENT)
            return [
                tuple(int(v) for v in m)
                for m in re.findall(r"rgb\((\d+), (\d+), (\d+)\)", gradient)
            ]

        for base in (
            palette.Palette(hue=27.0, chroma=0.2, source="cover", intensity=0.6),
            palette.Palette(hue=258.0, chroma=0.05, source="cover", intensity=0.1),
            palette.chosen_palette((0, 221, 255)),
        ):
            colours = stops(palette.matrix_gradient(base))
            # Not flat: every stop differs, with a deeper and a lighter one.
            self.assertEqual(len(set(colours)), 4, colours)
            values = [max(rgb) for rgb in colours]
            self.assertLess(min(values), 0.6 * 255, colours)
            whitest = max(min(rgb) / max(rgb) for rgb in colours)
            self.assertGreater(whitest, 0.3, colours)
            # Slight: the hues stay near the primary, never toward white.
            hues = [hue_of(rgb) for rgb in colours]
            span = max(palette.hue_distance(a, b) for a in hues for b in hues)
            self.assertLessEqual(span, 2 * palette.MATRIX_HUE_SPREAD + 20, colours)
            self.assertLess(whitest, 0.6, colours)

    def test_matrix_effects_take_the_matrix_gradient(self) -> None:
        base = palette.Palette(hue=27.0, chroma=0.2, source="cover")
        for effect in rules.MATRIX_EFFECTS:
            self.assertEqual(
                rules.effect_config(effect, base)["gradient"],
                palette.matrix_gradient(base),
            )
        self.assertEqual(
            rules.effect_config("melt", base)["gradient"], palette.gradient(base)
        )

    def test_pastel_coral_cover_reads_as_pink(self) -> None:
        # Like Funk Wav Bounces: a pale coral sunset reads as pink.
        sunset = cover(((248, 150, 130), 1400), ((20, 20, 30), 900))
        result = palette.extract_palette(sunset)
        assert result is not None
        self.assertEqual(result.hue, palette.PINK_HUE)
        # Saturated coral and orange covers keep their own hue.
        orange = palette.extract_palette(cover(((255, 120, 0), 1500), ((0, 0, 0), 800)))
        assert orange is not None
        self.assertNotEqual(orange.hue, palette.PINK_HUE)
        coral = palette.extract_palette(cover(((235, 80, 50), 1500), ((0, 0, 0), 800)))
        assert coral is not None
        self.assertNotEqual(coral.hue, palette.PINK_HUE)


class TestNeonSign(unittest.TestCase):
    def test_sign_joins_blue_purple_and_pink_songs(self) -> None:
        # The neon pink sign suits light blue through purple to hot pink, at
        # any intensity, and stays off for teal, green, yellow, orange and red.
        for intensity in (0.1, 0.5, 0.95):
            for name, wanted in (
                ("blue", True),
                ("deep blue", True),
                ("violet", True),
                ("purple", True),
                ("magenta", True),
                ("pink", True),
                ("teal", False),
                ("green", False),
                ("amber", False),
                ("orange", False),
                ("red", False),
            ):
                colour = palette.Palette(
                    hue=palette.NAMED_HUES[name],
                    chroma=0.15,
                    source="cover",
                    intensity=intensity,
                )
                self.assertEqual(palette.neon_sign(colour), wanted, (name, intensity))

    def test_sign_follows_the_colour_shown_after_steering(self) -> None:
        # Intense tracks steer sky blue into deep blue (still on) and orange
        # into red (still off).
        sky = palette.Palette(hue=215.0, chroma=0.12, source="cover", intensity=0.9)
        self.assertTrue(palette.neon_sign(sky))
        orange = palette.Palette(hue=60.0, chroma=0.15, source="cover", intensity=0.9)
        self.assertFalse(palette.neon_sign(orange))

    def test_picked_colours_decide_the_sign_and_white_leaves_it_off(self) -> None:
        self.assertTrue(palette.neon_sign(palette.chosen_palette((255, 0, 200))))
        self.assertFalse(palette.neon_sign(palette.chosen_palette((255, 140, 0))))
        self.assertFalse(palette.neon_sign(palette.chosen_palette((255, 255, 255))))


class TestDynamics(unittest.TestCase):
    BASE = palette.Palette(hue=120.0, chroma=0.12, source="cover")
    # LedFx schema ranges for the keys the director sets.
    RANGES = {
        ("melt", "speed"): (0.001, 1.0),
        ("lava_lamp", "speed"): (0.1, 15.0),
        ("scroll", "speed"): (1, 10),
        ("melt", "reactivity"): (0.0001, 1.0),
        ("lava_lamp", "reactivity"): (0.00001, 0.9),
        ("energy", "sensitivity"): (0.3, 0.99),
        ("power", "bass_decay_rate"): (0.0, 1.0),
        ("scroll", "decay"): (0.8, 1.0),
    }

    def test_faster_songs_run_faster(self) -> None:
        for effect in ("melt", "lava_lamp", "scroll"):
            slow = rules.effect_config(effect, self.BASE, rules.Features(bpm=60))
            fast = rules.effect_config(effect, self.BASE, rules.Features(bpm=175))
            self.assertLess(slow["speed"], fast["speed"], effect)
        self.assertIsInstance(
            rules.effect_config("scroll", self.BASE, rules.Features(bpm=120))["speed"],
            int,
        )

    def test_energy_raises_responsiveness(self) -> None:
        for effect, key in (
            ("melt", "reactivity"),
            ("lava_lamp", "reactivity"),
            ("energy", "sensitivity"),
            ("power", "bass_decay_rate"),
        ):
            quiet = rules.effect_config(effect, self.BASE, rules.Features(energy=0.1))
            loud = rules.effect_config(effect, self.BASE, rules.Features(energy=0.95))
            self.assertLess(quiet[key], loud[key], effect)

    def test_loud_sections_run_punchier_and_quiet_ones_calmer(self) -> None:
        features = rules.Features(bpm=100, energy=0.5)
        for effect, key in (
            ("melt", "speed"),
            ("melt", "reactivity"),
            ("energy", "sensitivity"),
        ):
            configs = [
                rules.effect_config(
                    effect, self.BASE, features, drive=sections.SECTION_DRIVE[name]
                )
                for name in (sections.QUIET, sections.NORMAL, sections.LOUD)
            ]
            quiet, normal, loud = (config[key] for config in configs)
            self.assertLess(quiet, normal, (effect, key))
            self.assertLess(normal, loud, (effect, key))

    def test_sections_move_dynamics_of_songs_without_features(self) -> None:
        unknown = rules.Features()
        self.assertNotIn("speed", rules.effect_config("melt", self.BASE, unknown))
        loud = rules.effect_config("melt", self.BASE, unknown, drive=0.25)
        quiet = rules.effect_config("melt", self.BASE, unknown, drive=-0.15)
        self.assertLess(quiet["speed"], loud["speed"])

    def test_values_stay_inside_ledfx_schema_ranges(self) -> None:
        for bpm in (0, 40, 120, 300):
            for energy, drive in itertools.product(
                (-1.0, 0.0, 0.5, 1.0, 2.0), (-0.15, 0.0, 0.25)
            ):
                features = rules.Features(bpm=bpm, energy=energy)
                for effect in rules.EFFECTS:
                    config = rules.effect_config(
                        effect, self.BASE, features, drive=drive
                    )
                    for (name, key), (low, high) in self.RANGES.items():
                        if name == effect:
                            self.assertGreaterEqual(config[key], low, (effect, key))
                            self.assertLessEqual(config[key], high, (effect, key))

    def test_unknown_inputs_keep_ledfx_defaults(self) -> None:
        for effect in rules.EFFECTS:
            plain = rules.effect_config(effect, self.BASE)
            unknown = rules.effect_config(effect, self.BASE, rules.Features())
            self.assertEqual(plain, unknown, effect)

    def test_strobe_is_a_drive_effect_with_track_colours(self) -> None:
        self.assertIn("strobe", rules.FAMILIES["drive"])
        self.assertRegex(
            rules.effect_config("strobe", self.BASE)["gradient"], CSS_GRADIENT
        )

    def test_override_dropdown_offers_exactly_the_director_effects(self) -> None:
        core = yaml.load(
            (ROOT / "home-assistant" / "core" / "configuration.yaml").read_text(),
            Loader=DuplicateKeySafeLoader,
        )
        profiles = core["music_director"]["profiles"]
        self.assertEqual(set(profiles), set(core["music_director"]["strips"].values()))
        self.assertEqual(
            len({profile["effect_select"] for profile in profiles.values()}),
            len(profiles),
        )
        for profile in profiles.values():
            helper = profile["effect_select"].split(".", 1)[1]
            options = core["input_select"][helper]["options"]
            self.assertEqual(options[:2], ["Auto", "Track Auto"])
            self.assertEqual(
                {option.lower().replace(" ", "_") for option in options[2:]},
                set(rules.EFFECTS),
            )
            self.assertIn(profile["default_effect"], rules.EFFECTS)


class TestIntensity(unittest.TestCase):
    def test_intense_families_and_energy_score_higher(self) -> None:
        calm = rules.intensity(rules.Features(genres=("R&B",)), "smooth")
        rap = rules.intensity(rules.Features(genres=("Rap",)), "bass")
        house = rules.intensity(rules.Features(energy=0.9), "drive")
        self.assertLess(calm, rap)
        self.assertLess(rap, house)
        quiet = rules.intensity(rules.Features(energy=0.1), "bass")
        loud = rules.intensity(rules.Features(energy=0.95), "bass")
        self.assertLess(quiet, loud)
        fast = rules.intensity(rules.Features(bpm=170), "smooth")
        slow = rules.intensity(rules.Features(bpm=60), "smooth")
        self.assertLess(slow, fast)
        for family in rules.FAMILIES:
            self.assertIn(family, rules.FAMILY_INTENSITY)

    def test_song_overrides_match_album_artist_and_title(self) -> None:
        orange = metadata.SongOverride(album="channel ORANGE", color="orange")
        self.assertTrue(
            orange.matches("Pyramids", "Frank Ocean", "channel ORANGE (Deluxe)")
        )
        self.assertFalse(orange.matches("Pyramids", "Frank Ocean", "Blonde"))
        exact = metadata.SongOverride(
            artist="The Weeknd", title="Blinding Lights", effect="strobe"
        )
        self.assertTrue(
            exact.matches("Blinding Lights", "The Weeknd, X", "After Hours")
        )
        self.assertFalse(exact.matches("Blinding Lights (Remix)", "The Weeknd", ""))
        self.assertFalse(metadata.SongOverride(color="red").matches("a", "b", "c"))
        self.assertIs(
            metadata.find_override(
                (exact, orange), "Sweet Life", "Frank Ocean", "channel ORANGE"
            ),
            orange,
        )

    def test_configured_overrides_are_valid(self) -> None:
        core = yaml.load(
            (ROOT / "home-assistant" / "core" / "configuration.yaml").read_text(),
            Loader=DuplicateKeySafeLoader,
        )
        director = core["music_director"]
        self.assertNotIn("color_select", director)
        self.assertNotIn("music_mode_color", core["input_select"])
        for item in director["overrides"]:
            self.assertTrue({"artist", "album", "title"} & set(item), item)
            if "color" in item:
                self.assertIsNotNone(palette.named_palette(item["color"]), item)
            if "effect" in item:
                self.assertIn(item["effect"], rules.EFFECTS, item)


class TestPins(unittest.TestCase):
    SEEDS = (
        metadata.SongOverride(artist="Drake", album="More Life", color="blue"),
        metadata.SongOverride(artist="The Weeknd", album="Dawn FM", effect="melt"),
    )

    def test_configured_colours_seed_once_and_unpinning_sticks(self) -> None:
        store = pins.Pins()
        self.assertTrue(store.seed(self.SEEDS))
        # Effect-only overrides are not pins.
        self.assertEqual(len(store.pins), 1)
        found = store.find("Passionfruit", "Drake", "More Life")
        assert found is not None
        self.assertEqual(found.color, "blue")
        self.assertTrue(store.unpin("Passionfruit", "Drake", "More Life"))
        self.assertFalse(store.seed(self.SEEDS))
        self.assertIsNone(store.find("Passionfruit", "Drake", "More Life"))

    def test_colour_and_effect_pins_are_set_and_cleared_independently(self) -> None:
        store = pins.Pins()
        store.update("HYFR", "Drake, Lil Wayne", "Take Care", effect="power")
        store.pin("Crew Love", "Drake", "Take Care", "#ff0000")
        found = store.find("Marvins Room", "Drake", "Take Care")
        assert found is not None
        self.assertEqual((found.color, found.effect), ("#ff0000", "power"))
        self.assertEqual(len(store.pins), 1)
        # Unpinning the colour keeps the effect.
        self.assertTrue(store.unpin("HYFR", "Drake", "Take Care"))
        found = store.find("HYFR", "Drake", "Take Care")
        assert found is not None
        self.assertEqual((found.color, found.effect), (None, "power"))
        # Clearing the effect too removes the pin.
        store.update("HYFR", "Drake", "Take Care", effect=None)
        self.assertEqual(store.pins, [])

    def test_effect_only_pins_survive_storage(self) -> None:
        store = pins.Pins()
        store.update("Slide", "Calvin Harris", "Funk Wav Bounces Vol. 1", effect="melt")
        restored = pins.Pins.from_data(json.loads(json.dumps(store.to_data())))
        found = restored.find("Slide", "Calvin Harris", "Funk Wav Bounces Vol. 1")
        assert found is not None
        self.assertEqual(found.effect, "melt")

    def test_pin_covers_the_album_and_replaces_an_old_pin(self) -> None:
        store = pins.Pins()
        store.pin("HYFR", "Drake, Lil Wayne", "Take Care", "#ff0000")
        store.pin("Marvins Room", "Drake", "Take Care (Deluxe)", "#00ddff")
        self.assertEqual(len(store.pins), 1)
        # Primary artist and album prefix: features and editions still match.
        found = store.find("Crew Love", "Drake, The Weeknd", "Take Care (Deluxe)")
        assert found is not None
        self.assertEqual(found.color, "#00ddff")
        self.assertIsNone(store.find("Hotline Bling", "Drake", "Views"))
        # Without an album the pin is for that song only.
        store.pin("Single", "Someone", "", "#123456")
        self.assertIsNotNone(store.find("Single", "Someone", ""))
        self.assertIsNone(store.find("Other", "Someone", ""))

    def test_store_round_trip_and_persistence(self) -> None:
        class Storage:
            def __init__(self, data: object) -> None:
                self.data = data
                self.saved: object = None

            async def async_load(self) -> object:
                return self.data

            def async_delay_save(self, data_func, delay: float = 0) -> None:
                self.saved = data_func()

        storage = Storage(None)
        store = pins.PinStore(storage)
        asyncio.run(store.async_load(self.SEEDS))
        self.assertEqual(
            storage.saved["pins"],
            [{"artist": "Drake", "album": "More Life", "color": "blue"}],
        )
        again = pins.PinStore(Storage(storage.saved))
        asyncio.run(again.async_load(self.SEEDS))
        self.assertEqual(again.pins.pins, store.pins.pins)
        self.assertEqual(again.pins.seeded, store.pins.seeded)

    def test_pinned_colours_render(self) -> None:
        for colour in ("blue", "#00ddff"):
            self.assertIsNotNone(palette.named_palette(colour, "override"))


class TestSections(unittest.TestCase):
    RATE = 30  # samples per second

    def play(self, tracker, parts):
        """Feed (seconds, level) parts; return [(time, new section)]."""
        changes, now = [], 0.0
        for seconds, level in parts:
            for _ in range(int(seconds * self.RATE)):
                now += 1 / self.RATE
                changed = tracker.add(level, now)
                if changed:
                    changes.append((round(now, 1), changed))
        return changes

    def test_chorus_gets_loud_and_bridge_gets_quiet(self) -> None:
        tracker = sections.SectionTracker()
        tracker.reset(0.0)
        changes = self.play(
            tracker, [(40, 1.0), (20, 1.7), (25, 1.0), (20, 0.5), (20, 1.0)]
        )
        names = [name for _, name in changes]
        self.assertIn(sections.LOUD, names)
        self.assertIn(sections.QUIET, names)
        loud_at = next(at for at, name in changes if name == sections.LOUD)
        # Caught within about 8 s of the chorus starting.
        self.assertTrue(40 < loud_at < 48.5, changes)

    def test_beats_and_fills_do_not_flip_sections(self) -> None:
        tracker = sections.SectionTracker()
        tracker.reset(0.0)
        # A steady verse with one-second hits every four seconds.
        parts = [(3, 1.0), (1, 1.8)] * 20
        self.assertEqual(self.play(tracker, parts), [])

    def test_warmup_silence_and_dwell(self) -> None:
        tracker = sections.SectionTracker()
        tracker.reset(0.0)
        self.assertEqual(self.play(tracker, [(30, 0.0)]), [])
        changes = self.play(tracker, [(40, 1.0), (30, 2.0), (3, 0.2), (30, 2.0)])
        for (a, _), (b, _) in zip(changes, changes[1:]):
            self.assertGreaterEqual(b - a, sections.MIN_DWELL_SECONDS)

    def test_strip_stays_bright(self) -> None:
        # The loudness sections never dim the strip much; only a timeline's
        # break goes near dark.
        for section in (sections.QUIET, sections.NORMAL, sections.LOUD):
            self.assertGreaterEqual(sections.SECTION_BRIGHTNESS[section], 0.8)
        self.assertEqual(sections.SECTION_BRIGHTNESS[sections.LOUD], 1.0)
        self.assertLess(sections.SECTION_BRIGHTNESS[sections.BLACKOUT], 0.15)

    def test_blackout_and_vocals_move_the_bulbs(self) -> None:
        pct = sections.bulb_brightness_pct
        self.assertLessEqual(pct(70, sections.BLACKOUT), 7)
        # No singing dims the bulbs a little; unknown (no timeline) does not.
        self.assertLess(pct(70, sections.NORMAL, vocals=False), 70)
        self.assertEqual(pct(70, sections.NORMAL, vocals=True), 70)
        self.assertEqual(pct(70, sections.NORMAL, vocals=None), 70)
        # A blackout is a blackout with or without vocals.
        self.assertEqual(
            pct(70, sections.BLACKOUT, vocals=False), pct(70, sections.BLACKOUT)
        )

    def test_section_colours_follow_labels_but_chosen_colours_hold(self) -> None:
        base = palette.Palette(
            hue=20.0, chroma=0.15, source="cover", related=(300.0,), intensity=0.5
        )
        self.assertEqual(choreo.section_variant(base, "chorus").hue, 300.0)
        self.assertIn(20.0, choreo.section_variant(base, "chorus").related)
        self.assertEqual(choreo.section_variant(base, "bridge").hue, 170.0)
        self.assertAlmostEqual(choreo.section_variant(base, "outro").hue, 35.0)
        self.assertIs(choreo.section_variant(base, "verse"), base)
        alone = palette.Palette(hue=200.0, chroma=0.15, source="cover")
        self.assertEqual(choreo.section_variant(alone, "chorus").hue, 240.0)
        chosen = palette.chosen_palette((255, 0, 0))
        self.assertIs(choreo.section_variant(chosen, "chorus"), chosen)

    def test_bulbs_dim_in_quiet_parts_and_lift_in_loud_ones(self) -> None:
        pct = sections.bulb_brightness_pct
        # Normal parts keep the Music Mode Brightness the slider shows.
        self.assertEqual(pct(70, sections.NORMAL), 70)
        self.assertLess(pct(70, sections.QUIET), 70)
        self.assertGreater(pct(70, sections.LOUD), 70)
        # Never above full or down to off.
        self.assertEqual(pct(100, sections.LOUD), 100)
        self.assertGreaterEqual(pct(1, sections.QUIET), 1)


class TestDrops(unittest.TestCase):
    RATE = 30  # samples per second

    def play(self, parts):
        """Feed (seconds, level) parts; return the drop times."""
        detector = sections.DropDetector()
        detector.reset(0.0)
        drops, now = [], 0.0
        for seconds, level in parts:
            for _ in range(int(seconds * self.RATE)):
                now += 1 / self.RATE
                if detector.add(level, now):
                    drops.append(round(now, 1))
        return drops

    def test_a_drop_after_a_build_flashes_once_quickly(self) -> None:
        drops = self.play([(40, 1.0), (10, 0.5), (20, 2.5)])
        self.assertEqual(len(drops), 1, drops)
        self.assertTrue(50 < drops[0] < 52, drops)

    def test_a_moderate_sustained_chorus_can_flash(self) -> None:
        drops = self.play([(40, 1.0), (6, 0.82), (8, 1.7)])
        self.assertEqual(len(drops), 1)
        self.assertTrue(46 < drops[0] < 49)

    def test_kicks_and_gaps_between_phrases_do_not_flash(self) -> None:
        verse = [(0.3, 2.5), (0.7, 0.8)] * 30 + [(0.5, 0.0), (1.5, 1.0)] * 10
        self.assertEqual(self.play([(30, 1.0), *verse, *verse]), [])

    def test_music_coming_back_after_a_pause_is_not_a_drop(self) -> None:
        self.assertEqual(self.play([(40, 1.0), (20, 0.0), (20, 1.5)]), [])

    def test_nothing_during_warmup_and_one_flash_per_cooldown(self) -> None:
        self.assertEqual(self.play([(5, 0.5), (10, 2.0)]), [])
        drops = self.play([(30, 1.0), (8, 0.5), (10, 2.5), (8, 0.5), (10, 2.5)])
        self.assertEqual(len(drops), 1, drops)


class TestMetadata(unittest.TestCase):
    def test_same_track_tolerates_punctuation_and_features(self) -> None:
        self.assertTrue(
            metadata.same_track(
                "Who Knows", "Daniel Caesar", "Who Knows?", "Daniel Caesar"
            )
        )
        self.assertTrue(metadata.same_track("Song", "A", "Song (feat. B)", "A, B"))
        self.assertFalse(metadata.same_track("Song", "A", "Other", "A"))
        self.assertFalse(metadata.same_track("", "A", "", "A"))

    def test_spotify_track_id(self) -> None:
        self.assertEqual(
            metadata.spotify_track_id("spotify:track:6DH13QYXK7lKkYHSU88N48"),
            "6DH13QYXK7lKkYHSU88N48",
        )
        self.assertIsNone(
            metadata.spotify_track_id("spotify:episode:6DH13QYXK7lKkYHSU88N48")
        )
        self.assertIsNone(metadata.spotify_track_id(None))

    def test_sources_merge_in_precedence_order(self) -> None:
        info = metadata.TrackInfo()
        metadata.apply_reccobeats(
            info,
            {
                "content": [
                    {
                        "tempo": 148.1,
                        "energy": 0.918,
                        "danceability": 0.355,
                        "acousticness": 0.001,
                        "isrc": "gbffp0300052",
                    }
                ]
            },
        )
        metadata.apply_library(
            info,
            {"match": {"genres": ["Rock"], "bpm": 150}, "matched_by": "isrc"},
        )
        metadata.apply_genres(info, ("alternative",), "musicbrainz")
        self.assertEqual(info.isrc, "GBFFP0300052")
        self.assertEqual(info.bpm, 148.1)  # ReccoBeats tempo beats file tags.
        self.assertEqual(info.genres, ("Rock",))  # Library genres beat fallbacks.
        self.assertEqual(info.sources, ["reccobeats", "library:isrc"])
        self.assertEqual(info.features().energy, 0.918)

    def test_missing_sources_leave_info_empty(self) -> None:
        info = metadata.TrackInfo()
        metadata.apply_reccobeats(info, {"content": []})
        metadata.apply_reccobeats(info, None)
        metadata.apply_library(info, {"match": None, "matched_by": None})
        metadata.apply_genres(
            info, metadata.musicbrainz_genres({"error": "x"}), "musicbrainz"
        )
        metadata.apply_genres(info, metadata.deezer_genres({"error": {}}), "deezer")
        self.assertEqual(info, metadata.TrackInfo())

    def test_library_bpm_fills_in_without_reccobeats(self) -> None:
        info = metadata.TrackInfo()
        metadata.apply_library(
            info, {"match": {"genres": [], "bpm": 92}, "matched_by": "title"}
        )
        self.assertEqual(info.bpm, 92)
        self.assertEqual(info.genres, ())

    def test_musicbrainz_artist_from_isrc_or_a_sure_search_hit(self) -> None:
        by_isrc = {
            "recordings": [
                {"title": "redrum", "artist-credit": [{"artist": {"id": "a21"}}]}
            ]
        }
        self.assertEqual(metadata.musicbrainz_artist(by_isrc), "a21")
        searched = {
            "recordings": [
                {
                    "score": 100,
                    "title": "Digital Dash (Remix)",
                    "artist-credit": [{"name": "Someone Else", "artist": {"id": "x"}}],
                },
                {
                    "score": 95,
                    "title": "Digital Dash",
                    "artist-credit": [
                        {"name": "Drake", "joinphrase": " & ", "artist": {"id": "d1"}},
                        {"name": "Future", "artist": {"id": "f1"}},
                    ],
                },
            ]
        }
        self.assertEqual(
            metadata.musicbrainz_artist(searched, "Digital Dash", "Drake, Future"), "d1"
        )
        unsure = {"recordings": [{**searched["recordings"][1], "score": 60}]}
        self.assertIsNone(metadata.musicbrainz_artist(unsure, "Digital Dash", "Drake"))
        self.assertIsNone(metadata.musicbrainz_artist({"error": "busy"}))

    def test_musicbrainz_genres_most_voted_first_without_occasions(self) -> None:
        body = {
            "genres": [
                {"name": "baroque pop", "count": 1},
                {"name": "christmas music", "count": 5},
                {"name": "traditional pop", "count": 9},
                {"name": "Vocal Jazz", "count": 7},
            ]
        }
        self.assertEqual(
            metadata.musicbrainz_genres(body),
            ("traditional pop", "vocal jazz", "baroque pop"),
        )
        self.assertEqual(metadata.musicbrainz_genres({}), ())

    def test_deezer_album_genres_by_isrc_or_search(self) -> None:
        self.assertEqual(
            metadata.deezer_album_id({"id": 1, "album": {"id": 302127}}), 302127
        )
        self.assertEqual(
            metadata.deezer_album_id({"data": [{"album": {"id": 7}}], "total": 1}), 7
        )
        self.assertIsNone(metadata.deezer_album_id({"data": []}))
        self.assertIsNone(metadata.deezer_album_id({"error": {"code": 800}}))
        album = {
            "genres": {
                "data": [{"id": 116, "name": "Rap/Hip Hop"}, {"id": 165, "name": "R&B"}]
            }
        }
        self.assertEqual(metadata.deezer_genres(album), ("Rap/Hip Hop", "R&B"))
        self.assertEqual(rules.genre_family(metadata.deezer_genres(album)), "bass")


class TestTrackCache(unittest.TestCase):
    INFO = metadata.TrackInfo(
        genres=("rap",), bpm=140.0, energy=0.8, sources=["library"]
    )
    COVER = palette.Palette(
        hue=29.0, chroma=0.2, source="cover", related=(40.0,), rgb=(255, 0, 0)
    )

    def test_entries_survive_a_restart_with_the_same_code(self) -> None:
        cache = trackcache.TrackCache(version="v1")
        key = trackcache.track_key("Playboi Carti", "Stop Breathing", "Whole Lotta Red")
        cache.put(key, trackcache.Entry(self.INFO, self.COVER))
        cache.put(
            trackcache.track_key("A", "B", "C"), trackcache.Entry(self.INFO, None)
        )
        restored = trackcache.TrackCache(version="v1")
        restored.load(json.loads(json.dumps(cache.to_data())))
        self.assertEqual(restored.get(key), trackcache.Entry(self.INFO, self.COVER))
        self.assertIsNone(restored.get(trackcache.track_key("A", "B", "C")).cover)

    def test_new_colour_code_starts_empty(self) -> None:
        cache = trackcache.TrackCache(version="v1")
        cache.put(
            trackcache.track_key("A", "B", "C"), trackcache.Entry(self.INFO, self.COVER)
        )
        newer = trackcache.TrackCache(version="v2")
        newer.load(cache.to_data())
        self.assertEqual(newer.entries, {})

    def test_malformed_entries_are_dropped(self) -> None:
        cache = trackcache.TrackCache(version="v1")
        cache.load(
            {
                "version": "v1",
                "tracks": {
                    "no separators": {"info": {}, "cover": None},
                    "A\nB\nC": {"info": {"unknown_field": 1}, "cover": None},
                    "D\nE\nF": {"info": {"genres": ["pop"]}, "cover": None},
                },
            }
        )
        self.assertEqual(list(cache.entries), ["D\nE\nF"])

    def test_oldest_entries_go_first(self) -> None:
        cache = trackcache.TrackCache(size=2)
        for name in ("one", "two", "three"):
            cache.put(
                trackcache.track_key("A", name, "X"), trackcache.Entry(self.INFO, None)
            )
        self.assertIsNone(cache.get(trackcache.track_key("A", "one", "X")))
        self.assertIsNotNone(cache.get(trackcache.track_key("A", "three", "X")))

    def test_find_matches_another_spelling_on_the_same_album_only(self) -> None:
        cache = trackcache.TrackCache()
        entry = trackcache.Entry(self.INFO, self.COVER)
        cache.put(
            trackcache.track_key(
                "Drake, 21 Savage",
                "Jimmy Cooks (feat. 21 Savage)",
                "Honestly, Nevermind",
            ),
            entry,
        )
        self.assertEqual(
            cache.find(
                trackcache.track_key("Drake", "Jimmy Cooks", "Honestly, Nevermind")
            ),
            entry,
        )
        self.assertIsNone(
            cache.find(trackcache.track_key("Drake", "Jimmy Cooks", "Other Album"))
        )

    def test_find_still_works_after_old_entries_are_evicted(self) -> None:
        cache = trackcache.TrackCache(size=2)
        old = trackcache.track_key("Drake", "Marvins Room", "Take Care")
        cache.put(old, trackcache.Entry(self.INFO, None))
        for name in ("Crew Love", "HYFR"):
            cache.put(
                trackcache.track_key("Drake", name, "Take Care"),
                trackcache.Entry(self.INFO, self.COVER),
            )
        self.assertIsNone(cache.find(old))
        self.assertIsNotNone(
            cache.find(
                trackcache.track_key(
                    "Drake, Lil Wayne", "HYFR (Hell Ya Fucking Right)", "Take Care"
                )
            )
        )
        self.assertEqual(len(cache.to_data()["tracks"]), 2)

    def test_decoded_covers_without_colour_are_remembered(self) -> None:
        cache = trackcache.TrackCache(version="v1")
        key = trackcache.track_key("Drake", "Too Good", "Views")
        cache.put(key, trackcache.Entry(self.INFO, None, checked=True))
        restored = trackcache.TrackCache(version="v1")
        restored.load(json.loads(json.dumps(cache.to_data())))
        entry = restored.get(key)
        assert entry is not None
        self.assertTrue(entry.checked)
        self.assertIsNone(entry.cover)

    def test_code_version_follows_the_colour_code(self) -> None:
        version = trackcache.code_version()
        self.assertEqual(len(version), 16)
        self.assertEqual(version, trackcache.code_version())


class FakeStorage:
    def __init__(self, data=None) -> None:
        self.data = data
        self.saved = []

    async def async_load(self):
        return self.data

    def async_delay_save(self, data_func, delay=0) -> None:
        self.saved.append(data_func())

    async def async_save(self, data) -> None:
        self.saved.append(data)
        self.data = data


class TestPlaylistStore(unittest.TestCase):
    def test_full_runs_replace_and_partial_runs_merge(self) -> None:
        storage = FakeStorage()
        store = trackcache.PlaylistStore(storage)
        song = trackcache.PlaylistSong("A\nB\nC", "https://i.scdn.co/x")
        asyncio.run(store.async_replace({"Pee": [song], "Old": []}, partial=False))
        asyncio.run(store.async_replace({"Pee 2": [song]}, partial=True))
        self.assertEqual(sorted(store.playlists), ["Old", "Pee", "Pee 2"])
        asyncio.run(store.async_replace({"Pee": [song]}, partial=False))
        self.assertEqual(list(store.playlists), ["Pee"])
        restored = trackcache.PlaylistStore(FakeStorage(storage.data))
        asyncio.run(restored.async_load())
        self.assertEqual(restored.playlists, {"Pee": [song]})

    def test_playlists_that_come_back_empty_keep_their_songs(self) -> None:
        store = trackcache.PlaylistStore(FakeStorage())
        song = trackcache.PlaylistSong("A\nB\nC", None)
        other = trackcache.PlaylistSong("D\nE\nF", None)
        asyncio.run(store.async_replace({"Pee": [song], "Bam": [other]}, partial=False))
        # Music Assistant still starting: every playlist empty.
        kept = asyncio.run(
            store.async_replace({"Pee": [], "Bam": [], "New": []}, partial=False)
        )
        self.assertEqual(sorted(kept), ["Bam", "Pee"])
        self.assertEqual(store.playlists, {"Pee": [song], "Bam": [other], "New": []})
        # A deleted playlist (not listed at all) still goes.
        asyncio.run(store.async_replace({"Pee": [other]}, partial=False))
        self.assertEqual(store.playlists, {"Pee": [other]})

    def test_malformed_songs_are_dropped(self) -> None:
        store = trackcache.PlaylistStore(
            FakeStorage({"P": [["A\nB\nC", None], ["bad", None], "x"], 5: []})
        )
        asyncio.run(store.async_load())
        self.assertEqual(
            store.playlists, {"P": [trackcache.PlaylistSong("A\nB\nC", None)]}
        )


class TestRichPlaylists(unittest.TestCase):
    """Flagged playlists pick the songs that get rich events."""

    def test_exact_names_pick_their_songs_once_and_report_unknown_ones(self) -> None:
        song = trackcache.PlaylistSong
        playlists = {
            "R&B🪻🌂🧞": [song("a", None), song("b", None)],
            "R&B☀️🌪️🍇": [song("c", None)],
            "Chill rap ": [song("b", None), song("d", None)],
        }
        keys, missing = trackcache.flagged_songs(
            playlists, ("R&B🪻🌂🧞", "Chill rap", "Typo")
        )
        # Emoji tell R&B playlists apart; a trailing space does not matter.
        self.assertEqual(keys, ["a", "b", "d"])
        self.assertEqual(missing, ["Typo"])


class TestReccoBeatsBatch(unittest.TestCase):
    def test_batch_body_splits_per_spotify_id(self) -> None:
        body = {
            "content": [
                {
                    "href": "https://open.spotify.com/track/0RyA3o15NOLJYtm9NlDu5c",
                    "tempo": 140,
                    "energy": 0.8,
                },
                {
                    "href": "https://open.spotify.com/track/0m1KYWlT6LhFRBDVq9UNx4",
                    "tempo": 92,
                },
                {"href": "not a track", "tempo": 1},
            ]
        }
        split = metadata.reccobeats_by_id(body)
        self.assertEqual(
            sorted(split), ["0RyA3o15NOLJYtm9NlDu5c", "0m1KYWlT6LhFRBDVq9UNx4"]
        )
        info = metadata.TrackInfo()
        metadata.apply_reccobeats(info, split["0RyA3o15NOLJYtm9NlDu5c"])
        self.assertEqual((info.bpm, info.energy), (140.0, 0.8))
        self.assertEqual(metadata.reccobeats_by_id(None), {})


class TestQueue(unittest.TestCase):
    BODY = {
        "currently_playing": {
            "type": "track",
            "name": "Rollin",
            "artists": [{"name": "Calvin Harris"}, {"name": "Future"}],
        },
        "queue": [
            {
                "type": "track",
                "id": "4iV5W9uYEdYUVa79Axb7Rh",
                "name": "Slide",
                "duration_ms": 230000,
                "artists": [
                    {"name": "Calvin Harris"},
                    {"name": "Frank Ocean"},
                    {"name": "Migos"},
                ],
                "album": {
                    "name": "Funk Wav Bounces Vol. 1",
                    "images": [
                        {"url": "https://i.scdn.co/640", "width": 640},
                        {"url": "https://i.scdn.co/300", "width": 300},
                        {"url": "https://i.scdn.co/64", "width": 64},
                    ],
                },
            }
        ],
    }

    def test_next_song_from_the_queue(self) -> None:
        queued = metadata.next_in_queue(self.BODY, "Rollin", "Calvin Harris, Future")
        self.assertEqual(
            queued,
            metadata.QueuedTrack(
                title="Slide",
                artist="Calvin Harris, Frank Ocean, Migos",
                album="Funk Wav Bounces Vol. 1",
                spotify_id="4iV5W9uYEdYUVa79Axb7Rh",
                duration=230.0,
                art_url="https://i.scdn.co/300",
            ),
        )

    def test_queue_for_another_song_or_without_a_song_next_is_ignored(self) -> None:
        self.assertIsNone(metadata.next_in_queue(self.BODY, "Slide", "Calvin Harris"))
        episode = {**self.BODY, "queue": [{"type": "episode", "name": "Podcast"}]}
        self.assertIsNone(metadata.next_in_queue(episode, "Rollin", "Calvin Harris"))
        self.assertIsNone(
            metadata.next_in_queue(
                {**self.BODY, "queue": []}, "Rollin", "Calvin Harris"
            )
        )
        self.assertIsNone(metadata.next_in_queue(None, "Rollin", "Calvin Harris"))


if __name__ == "__main__":
    unittest.main()
