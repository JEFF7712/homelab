"""Stateless room preview. Only synthetic track features reach this server."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "director.zip"))
from director import choreo, palette, rules, sections

GENRES = ("House", "Ambient", "Hip-hop", "Rock", "Soul", "Pop")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/studio.js": ("studio.js", "text/javascript"),
    "/three.js": ("/vendor/three.js.gz", "text/javascript"),
    "/room.json": ("/model/room.json", "application/json"),
}


def preview(genre: str, bpm: int, energy: int, mood: int) -> dict:
    if genre not in GENRES or not (
        60 <= bpm <= 180 and 0 <= energy <= 100 and 0 <= mood <= 100
    ):
        raise ValueError("Invalid track features")
    features = rules.Features(
        genres=(genre.lower(),), bpm=bpm, energy=energy / 100, valence=mood / 100
    )
    family = rules.classify(features)
    effect = rules.choose_effect(family, genre, None)
    base = palette.vibe_palette(
        features.genres,
        features.energy,
        features.valence,
        rules.tempo_level(bpm),
        rules.intensity(features, family),
    )
    beat = 60 / bpm
    timeline = {
        "sections": [
            {"start": n * beat, "label": label}
            for n, label in [
                (0, "intro"),
                (8, "verse"),
                (32, "chorus"),
                (48, "bridge"),
                (56, "outro"),
            ]
        ],
        "drops": [{"time": 24 * beat, "build_start": 20 * beat, "strength": 1}],
    }
    cues = []
    for cue in choreo.plan(timeline, False):
        variant = choreo.section_variant(base, cue.label)
        colors = palette.with_intensity(
            variant, base.intensity + sections.SECTION_INTENSITY[cue.section]
        )
        cues.append(
            dict(
                time=cue.time,
                name=cue.label or cue.kind,
                brightness=sections.SECTION_BRIGHTNESS[cue.section],
                drive=sections.SECTION_DRIVE[cue.section],
                colors=[palette.to_hex(c) for c in palette.triad(colors)],
            )
        )
    return dict(family=family, effect=effect, bpm=bpm, duration=64 * beat, cues=cues)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        try:
            url = urlsplit(self.path)
            if url.path == "/director":
                args = dict(parse_qsl(url.query, max_num_fields=4, strict_parsing=True))
                body = json.dumps(
                    preview(
                        args["genre"],
                        int(args["bpm"]),
                        int(args["energy"]),
                        int(args["mood"]),
                    )
                ).encode()
                mime = "application/json"
            elif url.path in ASSETS:
                path, mime = ASSETS[url.path]
                body = (ROOT / path).read_bytes()
            else:
                self.send_error(404)
                return
        except (KeyError, ValueError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; media-src blob:; frame-ancestors 'none'; base-uri 'none'",
        )
        if url.path == "/three.js":
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
