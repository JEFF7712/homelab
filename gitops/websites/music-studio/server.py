"""Room preview and isolated, in-memory LedFx sessions."""

import asyncio
import gzip
import hashlib
import json
import hmac
import os
import time
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "director.zip"))
from director import choreo, palette, rules, sections

GENRES = ("House", "Ambient", "Hip-hop", "Rock", "Soul", "Pop")
ASSETS = {
    "/bounce.bin": ("/visual/bounce.bin.gz", "application/octet-stream"),
    "/bounce.js": ("/visual/bounce.js", "text/javascript"),
    "/visibility.rgba": ("/visual/visibility.rgba.gz", "application/octet-stream"),
    "/seating.glb": ("/seating/seating.glb.gz", "model/gltf-binary"),
    "/textiles.glb": ("/furnishings/textiles.glb.gz", "model/gltf-binary"),
    "/joinery.glb": ("/furnishings/joinery.glb.gz", "model/gltf-binary"),
    "/score": ("index.html", "text/html; charset=utf-8"),
    "/score.js": ("/scores/score.js", "text/javascript"),
    "/installation.js": ("/scores/installation.js", "text/javascript"),
    "/rehearse.js": ("/scores/rehearse.js", "text/javascript"),
    "/fx-lang.js": ("/fx/fx-lang.js", "text/javascript"),
    "/fx-lib.js": ("/fx/fx-lib.js", "text/javascript"),
    "/fx-show.js": ("/fx/fx-show.js", "text/javascript"),
    "/fx-worker.js": ("/fx/fx-worker.js", "text/javascript"),
    "/stateside.json": ("/scores/stateside.json", "application/json"),
    "/shows.json": ("/scores/shows.json", "application/json"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/ui.css": ("/visual/ui.css", "text/css; charset=utf-8"),
    "/ui.js": ("/visual/ui.js", "text/javascript"),
    "/room.js": ("room.js", "text/javascript"),
    "/graphics.js": ("graphics.js", "text/javascript"),
    "/studio.js": ("studio.js", "text/javascript"),
    "/stage.js": ("stage.js", "text/javascript"),
    "/diffusion.js": ("/visual/diffusion.js", "text/javascript"),
    "/surfaces.js": ("/visual/surfaces.js", "text/javascript"),
    "/interior.js": ("/visual/interior.js", "text/javascript"),
    "/optics.js": ("/visual/optics.js", "text/javascript"),
    "/library.js": ("library.js", "text/javascript"),
    "/walk.js": ("walk.js", "text/javascript"),
    "/three.js": ("/vendor/three.js.gz", "text/javascript"),
    "/light.js": ("light.js", "text/javascript"),
    "/stream.js": ("stream.js", "text/javascript"),
    "/room.json": ("/model/room.json", "application/json"),
}

# The show renderer compiles effect programs to functions, so only its
# worker may evaluate code. A worker takes the policy of its own response.
WORKER = "/fx-worker.js"
WORKER_POLICY = "default-src 'none'; script-src 'self' 'unsafe-eval'"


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
            {
                "time": cue.time,
                "name": cue.label or cue.kind,
                "brightness": sections.SECTION_BRIGHTNESS[cue.section],
                "drive": sections.SECTION_DRIVE[cue.section],
                "colors": [palette.to_hex(c) for c in palette.triad(colors)],
            }
        )
    return {
        "family": family,
        "effect": effect,
        "bpm": bpm,
        "duration": 64 * beat,
        "cues": cues,
    }


def valid_controls(c: dict) -> bool:
    def number(k, lo, hi):
        return type(c.get(k)) is int and lo <= c[k] <= hi

    return (
        isinstance(c, dict)
        and c.get("genre") in GENRES
        and number("bpm", 60, 180)
        and number("mood", 0, 100)
        and number("energy", 0, 100)
        and number("power", 0, 100)
        and type(c.get("flash")) is bool
        and c.get("section") in ("", *choreo.SECTION_OF_LABEL)
        and isinstance(c.get("key"), str)
        and len(c["key"]) <= 64
        and isinstance(c.get("color"), str)
        and re.fullmatch(r"(?:#[a-fA-F0-9]{6})?", c["color"]) is not None
        and isinstance(c.get("art", ""), str)
        and re.fullmatch(r"(?:[a-f0-9]{864})?", c.get("art", "")) is not None
        and isinstance(c.get("bars"), list)
        and len(c["bars"]) in (4, 8)
        and all(v in ("group", "off", "track", *rules.EFFECTS) for v in c["bars"])
        and isinstance(c.get("effects"), dict)
        and all(
            c["effects"].get(k) in ("auto", "track", *rules.EFFECTS)
            for k in ("windows", "counter", "dining", "bars")
        )
    )


def application():
    from aiohttp import WSMsgType, web

    slots = asyncio.Semaphore(4)

    key = os.environ.pop("STUDIO_LIBRARY_KEY", "").encode()
    requests = asyncio.Semaphore(8)

    def valid_origin(request):
        # Access protects the public route. Reject cross-site WebSocket handshakes.
        origin = request.headers.get("Origin")
        local = (
            request.host in ("127.0.0.1:8811", "localhost:8811")
            and origin == f"http://{request.host}"
        )
        return local or origin == "https://music-studio.rupan.dev"

    async def library(request):
        from aiohttp import ClientError, ClientSession, ClientTimeout

        if not valid_origin(request):
            raise web.HTTPForbidden()
        if request.content_type != "application/json":
            raise web.HTTPBadRequest()
        if not key or requests.locked():
            raise web.HTTPServiceUnavailable()
        body = await request.read()
        now = str(int(time.time()))
        signature = hmac.digest(key, now.encode() + b"." + body, "sha256").hex()
        headers = {
            "X-Studio-Time": now,
            "X-Studio-Signature": signature,
            "Content-Type": "application/json",
        }
        timeout = ClientTimeout(total=None, sock_connect=5, sock_read=50)
        reply = None
        try:
            async with (
                requests,
                ClientSession(timeout=timeout) as client,
                client.post(
                    "http://10.0.30.15:8095/studio-library",
                    data=body,
                    headers=headers,
                    allow_redirects=False,
                ) as upstream,
            ):
                if upstream.status != 200 or upstream.content_type not in (
                    "application/json",
                    "application/octet-stream",
                ):
                    raise web.HTTPBadGateway()
                reply = web.StreamResponse(
                    headers={
                        "Cache-Control": "private, no-store",
                        "X-Content-Type-Options": "nosniff",
                    }
                )
                reply.content_type = upstream.content_type
                await reply.prepare(request)
                async for block in upstream.content.iter_chunked(65536):
                    await reply.write(block)
                return reply
        except (TimeoutError, ClientError, ConnectionError):
            if reply is not None and reply.prepared:
                if request.transport:
                    request.transport.close()
                return reply
            raise web.HTTPBadGateway() from None

    async def stream(request):
        if not valid_origin(request):
            raise web.HTTPForbidden()
        if slots.locked():
            raise web.HTTPServiceUnavailable()
        async with slots:
            ws = web.WebSocketResponse(
                max_msg_size=2048, heartbeat=25, receive_timeout=120, compress=False
            )
            await ws.prepare(request)
            scratch = tempfile.TemporaryDirectory()
            worker = await asyncio.create_subprocess_exec(
                sys.executable,
                "-Bu",
                str(ROOT / "engine.py"),
                scratch.name,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )

            async def read(n):
                return await asyncio.wait_for(worker.stdout.readexactly(n), 15)

            try:
                if await read(1) != b"R":
                    raise RuntimeError("LedFx initialization failed")
                await ws.send_json({"effects": rules.EFFECTS})
                configured = False
                start = asyncio.get_running_loop().time()
                credits = 90.0
                async for msg in ws:
                    now = asyncio.get_running_loop().time()
                    credits = min(90.0, credits + 90 * (now - start)) - 1
                    start = now
                    if credits < 0:
                        break
                    if msg.type == WSMsgType.TEXT:
                        cfg = json.loads(msg.data)
                        if not valid_controls(cfg):
                            break
                        worker.stdin.write(b"C" + json.dumps(cfg).encode() + b"\n")
                        if await read(1) != b"C":
                            break
                        configured = True
                    elif (
                        configured
                        and msg.type == WSMsgType.BINARY
                        and len(msg.data) == 1004
                    ):
                        worker.stdin.write(b"F" + msg.data)
                        await ws.send_bytes(await read(4 + 1 + 9 + 881 * 3 + 17))
                    else:
                        break
            except (
                ValueError,
                TimeoutError,
                asyncio.IncompleteReadError,
                ConnectionError,
            ):
                pass
            finally:
                if worker.returncode is None:
                    worker.kill()
                await worker.wait()
                scratch.cleanup()
                await ws.close()
            return ws

    # Mounted assets change only with a new pod, so hash each file once and
    # let browsers revalidate instead of downloading the room on every visit.
    cache: dict[str, tuple[bytes, str]] = {}

    def asset(path: str) -> tuple[bytes, str]:
        if path not in cache:
            body = (ROOT / path).read_bytes()
            cache[path] = (body, '"' + hashlib.sha256(body).hexdigest()[:32] + '"')
        return cache[path]

    # Published shows arrive in several ConfigMaps; merge them once.
    merged: list[bytes] = []

    async def published(request):
        if not merged:
            shows: dict = {}
            for path in sorted(Path("/programs").glob("*/programs.json.gz")):
                shows.update(json.loads(gzip.decompress(path.read_bytes())))
            body = json.dumps(shows, separators=(",", ":")).encode()
            merged.append(gzip.compress(body, mtime=0))
        return web.Response(
            body=merged[0],
            headers={
                "Cache-Control": "private, no-cache",
                "X-Content-Type-Options": "nosniff",
                "Content-Encoding": "gzip",
                "Content-Type": "application/json",
            },
        )

    async def get(request):
        headers = {
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; connect-src 'self' wss://music-studio.rupan.dev; style-src 'self' 'unsafe-inline'; media-src blob:; frame-ancestors 'none'; base-uri 'none'",
        }
        if request.path == "/director":
            try:
                args = request.query
                return web.json_response(
                    preview(
                        args["genre"],
                        int(args["bpm"]),
                        int(args["energy"]),
                        int(args["mood"]),
                    ),
                    headers=headers,
                )
            except (KeyError, ValueError):
                raise web.HTTPBadRequest()
        path, mime = ASSETS[request.path]
        if request.path == WORKER:
            headers["Content-Security-Policy"] = WORKER_POLICY
        body, etag = asset(path)
        headers["Cache-Control"] = "private, no-cache"
        headers["ETag"] = etag
        if etag in request.headers.get("If-None-Match", ""):
            return web.Response(status=304, headers=headers)
        if path.endswith(".gz"):
            headers["Content-Encoding"] = "gzip"
        headers["Content-Type"] = mime
        return web.Response(body=body, headers=headers)

    app = web.Application(client_max_size=2048)
    for path in (*ASSETS, "/director"):
        app.router.add_get(path, get)
    app.router.add_get("/frames", stream)
    app.router.add_get("/programs.json", published)
    app.router.add_post("/library", library)
    return app


if __name__ == "__main__":
    from aiohttp import web

    web.run_app(application(), host="0.0.0.0", port=8080, access_log=None)
