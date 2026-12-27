"""Read-only Music Studio catalog and stereo stream for the pinned MA runtime."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from collections import OrderedDict
from contextlib import aclosing
from typing import Any

PAGE = 50
SOURCES = ("filesystem_local", "spotify", "ytmusic")
KINDS = ("track", "playlist", "album")
SONG_TIMELINE = "http://song-timeline.media.svc.cluster.local:8890"
# Event and signal names the effect language accepts (drums.low, vocals.pitch).
EVENT = re.compile(r"^[a-z][a-z0-9_]*$")
SIGNAL = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")


def song_events(data: Any, duration: float) -> dict:
    """Only the event streams and dense signals of an events file that
    matches this timeline, or nothing."""
    # Versions 2 and 3 add six-stem, note and drum-kit streams (and fields
    # such as "separation", which are ignored); the format is unchanged.
    if not isinstance(data, dict) or data.get("version") not in (1, 2, 3):
        return {}
    length = data.get("duration")
    if not isinstance(length, (int, float)) or abs(length - duration) > 0.5:
        return {}
    events = {
        name: points
        for name, points in (data.get("events") or {}).items()
        if EVENT.match(name) and isinstance(points, list)
    }
    raw = data.get("signals") or {}
    signals = {
        name: value
        for name, value in raw.items()
        if SIGNAL.match(name) and isinstance(value, str)
    }
    if signals and isinstance(raw.get("fps"), (int, float)):
        signals["fps"] = raw["fps"]
    else:
        signals = {}
    return {"events": events, "signals": signals} if events or signals else {}


class Catalog:
    """Only return opaque references to items that Music Assistant supplied."""

    def __init__(self, mass: Any) -> None:
        self.mass = mass
        self.items: OrderedDict[str, tuple[str, str, str, int]] = OrderedDict()

    def describe(self, item: Any) -> dict | None:
        kind = str(item.media_type)
        if kind not in KINDS:
            return None
        provider = item.provider
        if provider != "library":
            source = self.mass.get_provider(provider)
            if not source or source.domain not in SOURCES:
                return None
        duration = int(getattr(item, "duration", 0) or 0)
        key = self.remember(kind, provider, str(item.item_id), duration)
        artists = ", ".join(a.name for a in getattr(item, "artists", []) or [])
        return dict(
            id=key,
            name=item.name,
            kind=kind,
            duration=duration,
            artist=artists or getattr(item, "owner", "") or "",
            source="library" if provider == "library" else source.domain,
        )

    def remember(self, kind: str, provider: str, item_id: str, duration: int) -> str:
        key = hashlib.sha256(f"{kind}\0{provider}\0{item_id}".encode()).hexdigest()
        self.items[key] = kind, provider, str(item_id), duration
        self.items.move_to_end(key)
        if len(self.items) > 32768:
            self.items.popitem(last=False)
        return key

    async def browse(self, data: dict) -> dict:
        from music_assistant_models.enums import MediaType

        music = self.mass.music
        offset = data.get("offset", 0)
        query = data.get("q", "")
        source = data.get("source", "all")
        kind = data.get("kind", "track")
        if (
            type(offset) is not int
            or not 0 <= offset <= 500_000
            or not isinstance(query, str)
            or len(query) > 120
            or "://" in query
            or source not in ("all", "library", *SOURCES)
            or kind not in KINDS
        ):
            raise ValueError
        if key := data.get("id"):
            parent, provider, item_id, _ = self.items[key]
            if parent == "playlist":
                rows = []
                async with aclosing(
                    music.playlists.tracks(item_id, provider)
                ) as tracks:
                    index = 0
                    async for item in tracks:
                        if index >= offset:
                            rows.append(item)
                        if len(rows) > PAGE:
                            break
                        index += 1
            elif parent == "album":
                rows = (await music.albums.tracks(item_id, provider))[
                    offset : offset + PAGE + 1
                ]
            else:
                raise ValueError
        elif query.strip() and source not in ("library", "filesystem_local"):
            result = await music.search(
                query.strip(),
                media_types=[MediaType(kind)],
                limit=PAGE,
                providers=["library", "spotify", "ytmusic"]
                if source == "all"
                else [source],
            )
            rows = list(getattr(result, kind + "s"))[offset : offset + PAGE + 1]
        else:
            controller = getattr(music, kind + "s")
            instances = [
                p.instance_id for p in self.mass.get_providers() if p.domain == source
            ]
            if source in SOURCES and not instances:
                return {"items": [], "more": False}
            rows = await controller.library_items(
                limit=PAGE + 1,
                offset=offset,
                search=query.strip() or None,
                summary=False,
                provider=instances if source in SOURCES else None,
            )
        return {
            "items": [d for row in rows[:PAGE] if (d := self.describe(row))],
            "more": len(rows) > PAGE,
        }

    async def timeline(self, key: str) -> dict:
        """Resolve a catalog track to the same local file for analysis and audio."""
        from aiohttp import ClientSession

        kind, provider, item_id, duration = self.items[key]
        if kind != "track" or provider != "library":
            raise ValueError
        track = await self.mass.music.tracks.get_library_item(item_id)
        for mapping in sorted(
            track.provider_mappings, key=lambda m: (m.provider_instance, m.item_id)
        ):
            if not mapping.available or mapping.provider_domain != "filesystem_local":
                continue
            source = self.mass.get_provider(mapping.provider_instance)
            if not source or source.domain != "filesystem_local":
                continue
            async with ClientSession() as client:
                async with client.get(
                    SONG_TIMELINE + "/timeline",
                    params={"path": mapping.item_id},
                    allow_redirects=False,
                ) as response:
                    if response.status == 202:
                        return {"status": "queued"}
                    if response.status in (400, 404):
                        continue
                    if response.status != 200:
                        raise RuntimeError("Timeline unavailable")
                    data = await response.json()
                if data["path"] != mapping.item_id:
                    raise ValueError
                # Event streams come with the timeline when analysed; a 202
                # queues the song and the timeline returns without them.
                async with client.get(
                    SONG_TIMELINE + "/events",
                    params={"path": mapping.item_id},
                    allow_redirects=False,
                ) as response:
                    if response.status == 200:
                        extra = song_events(await response.json(), data["duration"])
                    elif response.status in (202, 404):
                        extra = {}
                    else:
                        raise RuntimeError("Timeline unavailable")
            # Never forward library paths, provider identifiers or raw audio.
            fields = ("version", "duration", "beats", "sections", "drops", "stems")
            return {
                "status": "ready",
                "timeline": {name: data[name] for name in fields} | extra,
                "audio": self.remember(
                    kind, mapping.provider_instance, mapping.item_id, duration
                ),
            }
        return {"status": "missing"}

    async def audio(self, key: str, at: int) -> Any:
        from music_assistant_models.enums import ContentType, MediaType
        from music_assistant_models.media_items import AudioFormat

        kind, provider, item_id, duration = self.items[key]
        if kind != "track" or type(at) is not int or not 0 <= at <= max(duration, 0):
            raise ValueError
        if provider == "library":
            track = await self.mass.music.tracks.get_library_item(item_id)
            mappings = sorted(
                (
                    m
                    for m in track.provider_mappings
                    if m.available and m.provider_domain in SOURCES
                ),
                key=lambda m: SOURCES.index(m.provider_domain),
            )
            candidates = [(m.provider_instance, m.item_id) for m in mappings]
        else:
            candidates = [(provider, item_id)]
        fmt = AudioFormat(
            content_type=ContentType.PCM_S16LE,
            sample_rate=48000,
            bit_depth=16,
            channels=2,
        )
        for instance, identifier in candidates:
            source = self.mass.get_provider(instance)
            if not source or source.domain not in SOURCES:
                continue
            started = False
            try:
                details = await source.get_stream_details(identifier, MediaType.TRACK)
                if not details.duration and duration:
                    details.duration = duration
                if at and not details.allow_seek:
                    continue
                pcm = self.mass.streams.audio.get_media_stream(
                    details,
                    fmt,
                    seek_position=at,
                    chunk_seconds=0.25,
                    source_wait_timeout=3,
                )
                async with aclosing(pcm):
                    async for block in pcm:
                        started = True
                        yield block
                if started:
                    return
            except Exception as exc:
                logging.warning(
                    "Studio %s stream failed (%s)", source.domain, type(exc).__name__
                )
                if started:
                    raise
        raise RuntimeError("No available music source")


def authorized(key: bytes, timestamp: str, signature: str, body: bytes) -> bool:
    if (
        not timestamp.isascii()
        or not timestamp.isdecimal()
        or len(timestamp) > 12
        or abs(time.time() - int(timestamp)) > 45
    ):
        return False
    expected = hmac.digest(key, timestamp.encode() + b"." + body, "sha256").hex()
    return (
        bool(key)
        and signature.isascii()
        and secrets.compare_digest(signature, expected)
    )


def install(mass_type: Any) -> None:
    import json

    from aiohttp import web

    key = os.environ.pop("STUDIO_LIBRARY_KEY", "").encode()
    if not key:
        return
    start = mass_type.start

    async def with_library(self: Any) -> None:
        await start(self)
        catalog = Catalog(self)
        streams = asyncio.Semaphore(4)
        lookups = asyncio.Semaphore(6)

        async def serve(request: web.Request) -> web.StreamResponse:
            if not request.content_length or request.content_length > 2048:
                raise web.HTTPBadRequest()
            body = await request.read()
            if not authorized(
                key,
                request.headers.get("X-Studio-Time", ""),
                request.headers.get("X-Studio-Signature", ""),
                body,
            ):
                raise web.HTTPForbidden()
            response = None
            headers = {"Cache-Control": "private, no-store"}
            try:
                data = json.loads(body)
                if data["action"] in ("browse", "timeline"):
                    if lookups.locked():
                        raise web.HTTPServiceUnavailable()
                    async with lookups, asyncio.timeout(35):
                        result = (
                            await catalog.timeline(data["id"])
                            if data["action"] == "timeline"
                            else await catalog.browse(data)
                        )
                        return web.json_response(result, headers=headers)
                if data["action"] != "audio":
                    raise ValueError
                if streams.locked():
                    raise web.HTTPServiceUnavailable()
                async with (
                    streams,
                    aclosing(catalog.audio(data["id"], data.get("at", 0))) as pcm,
                ):
                    async with asyncio.timeout(45):
                        first = await anext(pcm)
                    response = web.StreamResponse(headers=headers)
                    response.content_type = "application/octet-stream"
                    await response.prepare(request)
                    await response.write(first)
                    async for block in pcm:
                        await response.write(block)
                    return response
            except web.HTTPException:
                raise
            except (ConnectionError, asyncio.CancelledError):
                raise
            except Exception as exc:
                logging.warning(
                    "Studio library request failed (%s)", type(exc).__name__
                )
                if response is not None and response.prepared:
                    if request.transport:
                        request.transport.close()
                    return response
                if isinstance(exc, (ValueError, KeyError, TypeError)):
                    raise web.HTTPBadRequest() from None
                raise web.HTTPBadGateway() from None

        self.webserver.register_dynamic_route("/studio-library", serve, "POST")

    mass_type.start = with_library
