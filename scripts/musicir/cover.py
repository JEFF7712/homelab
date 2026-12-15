"""Cover colours for the song document: the album art's colour groups and how
widely they spread, judged by the room lights' palette rules
(home-assistant/custom_components/music_director/palette.py), so a show and
the room agree on what a cover's colours are.

A one-colour cover gives a show one colour in shades; a cover of related
colours gives those; a cover of several unrelated colours gives each of them.
Decoding needs ffmpeg (in the default dev shell).
"""

from __future__ import annotations

import importlib.util
import math
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

RGB = tuple[int, int, int]
SIZE = 48
# LED shades of each cover colour: deep, main and bright.
SHADES = (0.42, 0.66, 0.84)
MIN_LED_CHROMA = 0.17
# Skin, brown and gold tones get a note from this share of the cover's colour.
WARM_NOTE = 0.25
GOLD = "#bc8713"


def _palette_module() -> ModuleType:
    name = "music_director_palette"
    if name in sys.modules:
        return sys.modules[name]
    path = (
        Path(__file__).resolve().parents[2]
        / "home-assistant/custom_components/music_director/palette.py"
    )
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def decode(image: Path, size: int = SIZE) -> list[RGB] | None:
    """The cover scaled to size x size RGB pixels, or None without ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    raw = subprocess.run(
        [ffmpeg, "-loglevel", "error", "-i", str(image), "-vf", f"scale={size}:{size}"]
        + ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True,
        capture_output=True,
    ).stdout
    return [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw) - 2, 3)]


def hue_name(hue: float) -> str:
    p = _palette_module()
    return min(p.NAMED_HUES, key=lambda n: p.hue_distance(p.NAMED_HUES[n], hue))


def describe(pixels: list[RGB]) -> dict[str, Any]:
    """The cover's kind (none, one, related, several) by the room's rules,
    its clean colour groups largest first with LED shades, and the share of
    its colour in skin, brown or gold tones, which those rules skip."""
    p = _palette_module()
    groups = [
        g
        for g in p._hue_groups(p.kmeans([p.rgb_to_oklab(px) for px in pixels]))
        if g[2] >= p.VIVID_CHROMA
    ]
    total = sum(g[0] for g in groups) or 1.0
    warm = round(sum(g[0] for g in groups if g[4]) / total, 2)
    palette = p.extract_palette(pixels)
    if palette is None:
        return {"kind": "none", "colours": [], "warm": warm}
    clean = [g for g in groups if not g[4]]
    clean_share = sum(g[0] for g in clean) or 1.0
    if palette.spread:
        kind = "several"
        hues = [
            g[3]
            for g in sorted(clean, key=lambda g: g[0], reverse=True)
            if g[0] >= clean_share * p.SIGNIFICANT_SHARE
        ]
    elif palette.related:
        kind, hues = "related", [palette.hue, *palette.related]
    else:
        kind, hues = "one", [palette.hue]
    colours = []
    for hue in hues:
        near = min(clean, key=lambda g: p.hue_distance(g[3], hue), default=None)
        chroma = max(near[2] if near else palette.chroma, MIN_LED_CHROMA)
        colours.append(
            {
                "name": hue_name(hue),
                "hue": round(hue),
                "share": round((near[0] / clean_share) if near else 1.0, 2),
                "shades": [
                    p.to_hex(p.oklch_to_rgb(lightness, chroma, hue))
                    for lightness in SHADES
                ],
            }
        )
    return {"kind": kind, "colours": colours, "warm": warm}


ADVICE = {
    "none": "Little colour on the cover: keep the show nearly monochrome (whites and one accent from the mood, genre or a small detail of the cover).",
    "one": "One colour: build the show from its shades alone (plus white for hits).",
    "related": "Related colours: use these, shifting between them by section.",
    "several": "Several distinct colours: use them all, one or two per section, so the show is as colourful as the cover.",
}


def lines(image: Path) -> list[str]:
    """The song document's cover-colours section."""
    pixels = decode(image)
    if pixels is None:
        return ["- Cover colours: ffmpeg is unavailable (use the default dev shell)."]
    info = describe(pixels)
    out = [f"- Cover colours ({info['kind']}): {ADVICE[info['kind']]}"]
    for colour in info["colours"]:
        out.append(
            f"  - {colour['name']} (hue {colour['hue']}, {math.floor(colour['share'] * 100)}%"
            f" of the cover's colour): deep {colour['shades'][0]}, main"
            f" {colour['shades'][1]}, bright {colour['shades'][2]}"
        )
    if info["warm"] >= WARM_NOTE:
        out.append(
            f"  - Also skin, brown or gold tones ({math.floor(info['warm'] * 100)}% of the"
            " cover's colour), which the room's lights skip. Look at the cover: use them"
            f" as gold (main {GOLD}) only when they are its subject (a gold statue), not faces."
        )
    return out
