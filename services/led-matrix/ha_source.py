"""Read cached Home Assistant playback state and follow entity events."""

from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from PIL import Image
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect
from websockets.sync.connection import Connection

from modes.base import (
    PRINT_ACTIVE_STATUSES,
    PRINT_DONE_STATUSES,
    HAState,
    PlaybackState,
    PrinterState,
)

# Bambu Lab sensor object-id suffixes mapped to PrinterState fields.
PRINTER_SENSORS = {
    "print_status": "status",
    "current_stage": "stage",
    "task_name": "task",
    "print_progress": "progress",
    "remaining_time": "remaining_hours",
    "current_layer": "layer",
    "total_layer_count": "total_layers",
    "nozzle_temperature": "nozzle_temp",
    "bed_temperature": "bed_temp",
}
PRINTER_TEXT_FIELDS = frozenset({"status", "stage", "task"})
PRINTER_INT_FIELDS = frozenset({"layer", "total_layers"})


class HomeAssistantSource:
    def __init__(
        self,
        base_url: str,
        token: str,
        entity: str | list[str],
        power_entity: str | None = None,
        mode_entity: str | None = None,
        brightness_entity: str | None = None,
        weather_entity: str | None = None,
        music_mode_entity: str | None = None,
        cycle_entity: str | None = None,
        fireworks_audio_entity: str | None = None,
        fireworks_volume_entity: str | None = None,
        fireworks_delay_entity: str | None = None,
        printer_prefix: str | None = None,
        stale_after: float = 120,
        on_update: Callable[[PlaybackState], None] | None = None,
        on_hub_update: Callable[[HAState], None] | None = None,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError("HA URL must be an HTTP(S) origin without credentials")
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("HA URL must not contain a path, query, or fragment")

        if isinstance(entity, str):
            entities = [e.strip() for e in entity.split(",") if e.strip()]
        elif isinstance(entity, (list, tuple)):
            entities = [str(e).strip() for e in entity if str(e).strip()]
        else:
            entities = []

        if (
            not token
            or not entities
            or any(not e.startswith("media_player.") for e in entities)
            or stale_after <= 0
        ):
            raise ValueError(
                "HA token, media_player entity and positive stale timeout are required"
            )
        self.base_url = base_url.rstrip("/")
        self.ws_url = urlunsplit(
            (
                "wss" if parsed.scheme == "https" else "ws",
                parsed.netloc,
                "/api/websocket",
                "",
                "",
            )
        )
        self.token = token
        self.entities = entities
        self.entity = entities[0]
        self.power_entity = power_entity
        self.mode_entity = mode_entity
        self.brightness_entity = brightness_entity
        self.weather_entity = weather_entity
        self.music_mode_entity = music_mode_entity
        self.cycle_entity = cycle_entity
        self.fireworks_audio_entity = fireworks_audio_entity
        self.fireworks_volume_entity = fireworks_volume_entity
        self.fireworks_delay_entity = fireworks_delay_entity
        self.printer_entities = (
            {
                f"sensor.{printer_prefix}_{suffix}": field
                for suffix, field in PRINTER_SENSORS.items()
            }
            if printer_prefix
            else {}
        )
        self._printer_last_status = ""
        self.stale_after = stale_after
        self.on_update = on_update
        self.on_hub_update = on_hub_update
        self._state = PlaybackState()
        self._states_by_entity: dict[str, PlaybackState] = {}
        self._hub_state = HAState(power=not power_entity)
        self._compact: dict[str, Any] = {}
        self._compact_by_entity: dict[str, dict[str, Any]] = {}
        self._connected = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._socket: Connection | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="ha-events")
        self._heartbeat_interval = 20.0
        self._heartbeat_timeout = 10.0

    def start(self) -> None:
        self._thread.start()

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def close(self) -> None:
        self._stop.set()
        if self._socket:
            self._socket.close()
        self._thread.join(timeout=12)

    def snapshot(self) -> PlaybackState:
        with self._lock:
            state = self._state
            connected = self._connected
        if not connected or (
            state.playing and time.time() - state.updated_at > self.stale_after
        ):
            return replace(state, available=False, playing=False)
        return state

    def _select_best_state(self) -> PlaybackState:
        # Assumes caller holds self._lock
        # 1. Prioritize entities actively playing (pick newest updated)
        playing_states = [
            s for s in self._states_by_entity.values() if s.available and s.playing
        ]
        if playing_states:
            return max(playing_states, key=lambda s: s.updated_at)

        # 2. Entities paused with metadata (title or artwork)
        paused_states = [
            s
            for s in self._states_by_entity.values()
            if s.available and (s.title or s.artwork_url)
        ]
        if paused_states:
            return max(paused_states, key=lambda s: s.updated_at)

        # 3. Any available entity
        available_states = [s for s in self._states_by_entity.values() if s.available]
        if available_states:
            return max(available_states, key=lambda s: s.updated_at)

        # 4. Primary entity state if present
        if self.entity in self._states_by_entity:
            return self._states_by_entity[self.entity]

        # 5. Fallback to newest entity state or empty
        if self._states_by_entity:
            return max(self._states_by_entity.values(), key=lambda s: s.updated_at)
        return PlaybackState()

    def apply_state(self, value: dict[str, Any] | None) -> None:
        if value is None:
            with self._lock:
                self._states_by_entity.clear()
                self._state = PlaybackState()
            if self.on_update:
                try:
                    self.on_update(PlaybackState())
                except Exception:
                    pass
            return
        entity_id = value.get("entity_id")
        if entity_id not in self.entities:
            return
        attributes = value.get("attributes") or {}
        try:
            updated_at = datetime.fromisoformat(value["last_updated"]).timestamp()
        except (KeyError, TypeError, ValueError):
            updated_at = 0.0
        has_art = bool(attributes.get("entity_picture"))
        is_active = value.get("state") in ("playing", "paused") or (
            value.get("state") == "idle" and has_art
        )
        state = PlaybackState(
            available=is_active,
            playing=value.get("state") == "playing",
            title=str(attributes.get("media_title") or ""),
            artist=str(attributes.get("media_artist") or ""),
            artwork_url=str(attributes.get("entity_picture") or ""),
            updated_at=updated_at,
        )
        with self._lock:
            existing = self._states_by_entity.get(entity_id)
            if existing is not None and updated_at < existing.updated_at:
                return
            self._states_by_entity[entity_id] = state
            selected = self._select_best_state()
            if selected != self._state:
                self._state = selected
                notify = True
            else:
                notify = False
        if notify and self.on_update:
            try:
                self.on_update(selected)
            except Exception:
                pass

    def hub_state(self) -> HAState:
        with self._lock:
            return replace(self._hub_state, connected=self._connected)

    def _apply_hub_entity(self, entity_id: str, compact: dict[str, Any] | None) -> None:
        with self._lock:
            state_val = compact.get("s") if compact else None
            attrs = compact.get("a", {}) if compact else {}

            power = self._hub_state.power
            mode = self._hub_state.mode
            brightness = self._hub_state.brightness
            weather_temp = self._hub_state.weather_temp
            weather_condition = self._hub_state.weather_condition
            weather_unit = self._hub_state.weather_unit
            music_mode = self._hub_state.music_mode
            cycle = self._hub_state.cycle
            fireworks_audio = self._hub_state.fireworks_audio
            fireworks_volume = self._hub_state.fireworks_volume
            fireworks_delay = self._hub_state.fireworks_delay
            printer = self._hub_state.printer

            if entity_id in self.printer_entities:
                printer = self._apply_printer_field(
                    printer, self.printer_entities[entity_id], compact
                )
            elif entity_id == self.fireworks_audio_entity:
                fireworks_audio = state_val == "on"
            elif entity_id in (
                self.fireworks_volume_entity,
                self.fireworks_delay_entity,
            ):
                try:
                    if state_val is None:
                        raise ValueError("missing audio setting")
                    number = float(state_val)
                    if not math.isfinite(number):
                        raise ValueError("non-finite audio setting")
                    if entity_id == self.fireworks_volume_entity:
                        fireworks_volume = max(0.0, min(1.0, number / 100))
                    else:
                        fireworks_delay = max(0.0, min(1.0, number / 1000))
                except (TypeError, ValueError):
                    if entity_id == self.fireworks_volume_entity:
                        fireworks_volume = 0.0
            elif entity_id == self.power_entity:
                power = state_val == "on"
            elif entity_id == self.mode_entity:
                mode = (
                    str(state_val)
                    if state_val and state_val not in ("unavailable", "unknown")
                    else "Auto"
                )
            elif entity_id == self.music_mode_entity:
                music_mode = state_val == "on"
            elif entity_id == self.cycle_entity:
                cycle = (state_val != "off") if state_val is not None else True
            elif entity_id == self.brightness_entity:
                if state_val is not None:
                    try:
                        b = float(state_val)
                        if b > 1.0:
                            b = b / 100.0
                        brightness = max(0.05, min(1.0, b))
                    except (ValueError, TypeError):
                        pass
            elif entity_id == self.weather_entity:
                if state_val and state_val not in ("unavailable", "unknown"):
                    weather_condition = str(state_val)
                if attrs:
                    if "temperature" in attrs:
                        try:
                            weather_temp = float(attrs["temperature"])
                        except (ValueError, TypeError):
                            pass
                    if "temperature_unit" in attrs:
                        weather_unit = str(attrs["temperature_unit"])

            new_hub_state = HAState(
                connected=self._connected,
                power=power,
                mode=mode,
                brightness=brightness,
                weather_temp=weather_temp,
                weather_condition=weather_condition,
                weather_unit=weather_unit,
                music_mode=music_mode,
                cycle=cycle,
                fireworks_audio=fireworks_audio,
                fireworks_volume=fireworks_volume,
                fireworks_delay=fireworks_delay,
                printer=printer,
            )
            changed = new_hub_state != self._hub_state
            self._hub_state = new_hub_state

        if changed and self.on_hub_update:
            try:
                self.on_hub_update(new_hub_state)
            except Exception:
                pass

    def _apply_printer_field(
        self, printer: PrinterState, field: str, compact: dict[str, Any] | None
    ) -> PrinterState:
        """Caller holds self._lock."""
        raw = compact.get("s") if compact else None
        if raw in ("unavailable", "unknown"):
            raw = None
        if field == "status":
            status = str(raw or "")
            finished_at = printer.finished_at
            if status in PRINT_ACTIVE_STATUSES:
                finished_at = None
            elif (
                status in PRINT_DONE_STATUSES
                and self._printer_last_status in PRINT_ACTIVE_STATUSES
            ):
                # Only an observed transition counts as a fresh finish: after
                # an HA restart the idle printer reports "finish" again with a
                # new last_changed.
                changed_at = compact.get("lc") if compact else None
                finished_at = (
                    float(changed_at)
                    if isinstance(changed_at, (int, float))
                    else time.time()
                )
            if status and status != "offline":
                self._printer_last_status = status
            return replace(printer, status=status, finished_at=finished_at)
        if field in PRINTER_TEXT_FIELDS:
            return replace(printer, **{field: str(raw or "")})
        number: float | None
        try:
            number = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            number = None
        if number is not None and not math.isfinite(number):
            number = None
        if field in PRINTER_INT_FIELDS:
            return replace(
                printer, **{field: int(number) if number is not None else None}
            )
        return replace(printer, **{field: number})

    def handle_event(self, message: dict[str, Any]) -> None:
        if message.get("type") == "event" and message.get("id") == 1:
            event = message.get("event", {})
            hub_entities = {
                e
                for e in [
                    self.power_entity,
                    self.mode_entity,
                    self.brightness_entity,
                    self.weather_entity,
                    self.music_mode_entity,
                    self.cycle_entity,
                    self.fireworks_audio_entity,
                    self.fireworks_volume_entity,
                    self.fireworks_delay_entity,
                    *self.printer_entities,
                ]
                if e
            }
            media_entities = set(self.entities)

            removed = set(event.get("r", []))
            if removed:
                for ent in removed:
                    self._compact_by_entity.pop(ent, None)
                    if ent in media_entities:
                        with self._lock:
                            self._states_by_entity.pop(ent, None)
                            new_selected = self._select_best_state()
                            changed = new_selected != self._state
                            self._state = new_selected
                        if ent == self.entity:
                            self._compact = {}
                        if changed and self.on_update:
                            try:
                                self.on_update(new_selected)
                            except Exception:
                                pass
                    elif ent in hub_entities:
                        self._apply_hub_entity(ent, None)

            additions = event.get("a", {})
            for ent, val in additions.items():
                self._compact_by_entity[ent] = val
                if ent in media_entities:
                    if ent == self.entity:
                        self._compact = val
                    timestamp = val.get("lu", val.get("lc", 0))
                    self.apply_state(
                        {
                            "entity_id": ent,
                            "state": val.get("s"),
                            "attributes": dict(val.get("a", {})),
                            "last_updated": datetime.fromtimestamp(
                                timestamp, UTC
                            ).isoformat(),
                        }
                    )
                elif ent in hub_entities:
                    self._apply_hub_entity(ent, val)

            changes = event.get("c", {})
            for ent, diff in changes.items():
                compact = self._compact_by_entity.setdefault(ent, {})
                diff_additions = diff.get("+", {})
                if "lc" in diff_additions and "lu" not in diff_additions:
                    compact.pop("lu", None)
                for key, value in diff_additions.items():
                    if key == "a":
                        compact.setdefault("a", {}).update(value)
                    else:
                        compact[key] = value
                for key in diff.get("-", {}).get("a", []):
                    compact.get("a", {}).pop(key, None)

                if ent in media_entities:
                    if ent == self.entity:
                        self._compact = compact
                    timestamp = compact.get("lu", compact.get("lc", 0))
                    self.apply_state(
                        {
                            "entity_id": ent,
                            "state": compact.get("s"),
                            "attributes": dict(compact.get("a", {})),
                            "last_updated": datetime.fromtimestamp(
                                timestamp, UTC
                            ).isoformat(),
                        }
                    )
                elif ent in hub_entities:
                    self._apply_hub_entity(ent, compact)

    def _session(self, socket: Connection) -> None:
        if json.loads(socket.recv(timeout=10)).get("type") != "auth_required":
            raise PermissionError("Unexpected HA authentication response")
        socket.send(json.dumps({"type": "auth", "access_token": self.token}))
        if json.loads(socket.recv(timeout=10)).get("type") != "auth_ok":
            raise PermissionError("HA authentication failed")
        entity_ids = [
            e
            for e in [
                *self.entities,
                self.power_entity,
                self.mode_entity,
                self.brightness_entity,
                self.weather_entity,
                self.music_mode_entity,
                self.cycle_entity,
                self.fireworks_audio_entity,
                self.fireworks_volume_entity,
                self.fireworks_delay_entity,
                *self.printer_entities,
            ]
            if e
        ]
        socket.send(
            json.dumps(
                {
                    "id": 1,
                    "type": "subscribe_entities",
                    "entity_ids": entity_ids,
                }
            )
        )
        response = json.loads(socket.recv(timeout=10))
        if (
            response.get("id") != 1
            or response.get("type") != "result"
            or not response.get("success")
        ):
            raise PermissionError("HA entity subscription failed")
        self._compact_by_entity = {}
        self._compact = {}
        self.apply_state(None)
        with self._lock:
            self._connected = True
            self._hub_state = replace(self._hub_state, connected=True)
        print(f"[HA] Subscribed to {', '.join(entity_ids)}", flush=True)
        last_ping = time.monotonic()
        pending_ping = None
        ping_id = 2
        while not self._stop.is_set():
            now = time.monotonic()
            if pending_ping is not None and now - last_ping > self._heartbeat_timeout:
                raise TimeoutError("HA heartbeat timed out")
            if pending_ping is None and now - last_ping >= self._heartbeat_interval:
                socket.send(json.dumps({"id": ping_id, "type": "ping"}))
                pending_ping = ping_id
                ping_id += 1
                last_ping = now
            try:
                message = json.loads(socket.recv(timeout=1))
                if (
                    message.get("type") == "pong" and message.get("id") == pending_ping
                ) or (message.get("type") == "event" and message.get("id") == 1):
                    pending_ping = None
                    last_ping = time.monotonic()
                self.handle_event(message)
            except TimeoutError:
                continue

    def _run(self) -> None:
        retry = 1.0
        while not self._stop.is_set():
            connected_at = time.monotonic()
            try:
                with connect(
                    self.ws_url,
                    ping_interval=None,
                    proxy=None,
                    open_timeout=10,
                    close_timeout=2,
                    max_size=1024 * 1024,
                ) as socket:
                    self._socket = socket
                    self._session(socket)
            except (
                OSError,
                WebSocketException,
                ValueError,
                PermissionError,
                requests.RequestException,
            ) as error:
                if not self._stop.is_set():
                    print(
                        f"[HA] Connection unavailable ({type(error).__name__}); reconnecting",
                        flush=True,
                    )
            finally:
                self._socket = None
                with self._lock:
                    self._connected = False
                    self._hub_state = replace(
                        self._hub_state, connected=False, power=not self.power_entity
                    )
            if time.monotonic() - connected_at > 30:
                retry = 1.0
            if self._stop.wait(retry):
                break
            retry = min(retry * 2, 60)

    def fetch_artwork(self, picture: str) -> Image.Image:
        url = urljoin(self.base_url + "/", picture)
        parsed = urlsplit(url)
        same_origin = (parsed.scheme, parsed.netloc) == (
            urlsplit(self.base_url).scheme,
            urlsplit(self.base_url).netloc,
        )
        if parsed.username or parsed.password or parsed.fragment:
            raise ValueError("Invalid artwork URL")
        if same_origin:
            if not parsed.path.startswith("/api/media_player_proxy/"):
                raise ValueError("Only the HA artwork proxy may receive HA credentials")
            headers = {"Authorization": f"Bearer {self.token}"}
        else:
            if parsed.scheme != "https" or parsed.hostname in (
                "api.spotify.com",
                "accounts.spotify.com",
            ):
                raise ValueError(
                    "External artwork must use HTTPS and cannot use Spotify API endpoints"
                )
            headers = {}
        with requests.get(
            url, headers=headers, timeout=10, allow_redirects=True, stream=True
        ) as response:
            if response.status_code != 200:
                raise ConnectionError(f"Artwork returned HTTP {response.status_code}")
            payload = bytearray()
            for chunk in response.iter_content(65536):
                payload.extend(chunk)
                if len(payload) > 4 * 1024 * 1024:
                    raise ValueError("Artwork exceeds 4 MiB")
        with Image.open(BytesIO(payload)) as image:
            result = image.convert("RGB")
            result.thumbnail((128, 128))
            return result


class ArtworkCache:
    """Fetch artwork off the render thread, keeping recent images decoded.

    get() serves the cover on screen; prefetch() warms covers of upcoming
    tracks so a track change can show its cover on the next frame. A
    prefetch only starts when no fetch is in flight, so one worker always
    stays free for the current cover.
    """

    MAX_IMAGES = 8
    WORKERS = 2

    def __init__(self, source: HomeAssistantSource | HybridPlaybackSource) -> None:
        self.source = source
        self._executor = ThreadPoolExecutor(
            max_workers=self.WORKERS, thread_name_prefix="artwork"
        )
        self._pending: dict[str, Future[Image.Image]] = {}
        self._retry_at: dict[str, float] = {}
        self._images: OrderedDict[str, Image.Image] = OrderedDict()

    def _collect(self) -> None:
        for url, future in list(self._pending.items()):
            if not future.done():
                continue
            del self._pending[url]
            try:
                self._images[url] = future.result()
                self._images.move_to_end(url)
                while len(self._images) > self.MAX_IMAGES:
                    self._images.popitem(last=False)
            except (OSError, ValueError, requests.RequestException) as error:
                self._retry_at[url] = time.monotonic() + 60
                while len(self._retry_at) > self.MAX_IMAGES:
                    self._retry_at.pop(next(iter(self._retry_at)))
                print(
                    f"[Artwork] Fetch failed ({type(error).__name__}); retry delayed",
                    flush=True,
                )

    def _submit(self, url: str) -> bool:
        if time.monotonic() < self._retry_at.get(url, 0.0):
            return False
        self._retry_at.pop(url, None)
        self._pending[url] = self._executor.submit(self.source.fetch_artwork, url)
        return True

    def get(self, url: str) -> Image.Image | None:
        self._collect()
        if not url:
            return None
        if url in self._images:
            self._images.move_to_end(url)
            return self._images[url]
        if url not in self._pending and len(self._pending) < self.WORKERS:
            self._submit(url)
        return None

    def prefetch(self, urls: Iterable[str]) -> None:
        self._collect()
        if self._pending:
            return
        for url in urls:
            if url and url not in self._images and self._submit(url):
                return

    def close(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)


# The disc is 60 px and fetch_artwork thumbnails to 128 px, so the smallest
# Spotify rendition at least this wide (300 px, not 640 px) loses nothing and
# downloads and decodes several times faster.
ARTWORK_MIN_WIDTH = 128
# Covers of this many upcoming queue tracks are prefetched.
UPCOMING_ARTWORK = 2
# A playing track is re-polled this long after its expected end.
TRACK_END_SLACK = 0.5
MIN_TRACK_END_POLL = 1.0


def artwork_url(item: dict[str, Any]) -> str:
    images = item.get("album", {}).get("images") or item.get("images") or []
    images = [image for image in images if image.get("url")]
    if not images:
        return ""
    wide_enough = [
        image
        for image in images
        if isinstance(image.get("width"), int) and image["width"] >= ARTWORK_MIN_WIDTH
    ]
    if wide_enough:
        return str(min(wide_enough, key=lambda image: image["width"])["url"])
    return str(images[0]["url"])


def upcoming_artwork(queue: dict[str, Any] | None) -> tuple[str, ...]:
    """Distinct cover URLs of the next queue entries, in play order."""
    if not isinstance(queue, dict):
        return ()
    urls: list[str] = []
    for item in queue.get("queue") or []:
        if not isinstance(item, dict):
            continue
        url = artwork_url(item)
        if url and url not in urls:
            urls.append(url)
            if len(urls) == UPCOMING_ARTWORK:
                break
    return tuple(urls)


def seconds_remaining(data: dict[str, Any] | None) -> float | None:
    """Seconds until the playing item ends, from a currently-playing reply."""
    if not data or not data.get("item"):
        return None
    progress = data.get("progress_ms")
    duration = data["item"].get("duration_ms")
    if not isinstance(progress, int) or not isinstance(duration, int):
        return None
    return max(0.0, (duration - progress) / 1000.0)


def push_artwork_url(url: str) -> str:
    """Spotify desktop's MPRIS cover is sometimes an open.spotify.com/image
    link; the same image is served by i.scdn.co, the only host the matrix may
    fetch from."""
    prefix = "https://open.spotify.com/image/"
    if url.startswith(prefix):
        return "https://i.scdn.co/image/" + url[len(prefix) :]
    return url if url.startswith("https://") else ""


def parse_push_message(
    data: dict[str, Any], now: float | None = None
) -> PlaybackState | None:
    """A laptop MPRIS update; None when its Spotify player stopped or quit."""
    status = data.get("status")
    if status not in ("Playing", "Paused"):
        return None
    return PlaybackState(
        available=True,
        playing=status == "Playing",
        title=str(data.get("title") or ""),
        artist=str(data.get("artist") or ""),
        artwork_url=push_artwork_url(str(data.get("art_url") or "")),
        updated_at=time.time() if now is None else now,
    )


def parse_spotify_state(
    data: dict[str, Any] | None, now: float | None = None
) -> PlaybackState:
    timestamp = time.time() if now is None else now
    if not data:
        return PlaybackState(
            available=False,
            playing=False,
            title="",
            artist="",
            artwork_url="",
            updated_at=timestamp,
        )
    is_playing = bool(data.get("is_playing", False))
    item = data.get("item")
    if not item:
        return PlaybackState(
            available=False,
            playing=is_playing,
            title="",
            artist="",
            artwork_url="",
            updated_at=timestamp,
        )
    title = str(item.get("name") or "")
    if "artists" in item:
        artist = ", ".join(
            str(a.get("name") or "") for a in item.get("artists", []) if a.get("name")
        )
    elif "show" in item:
        artist = str(item.get("show", {}).get("name") or "")
    else:
        artist = ""
    return PlaybackState(
        available=True,
        playing=is_playing,
        title=title,
        artist=artist,
        artwork_url=artwork_url(item),
        updated_at=timestamp,
    )


class HybridPlaybackSource:
    def __init__(
        self,
        ha_source: HomeAssistantSource,
        spotify_client: Any,
        poll_interval_playing: float = 1.0,
        poll_interval_paused: float | None = None,
        poll_interval_idle: float = 5.0,
        quota_cooldown: float = 3600.0,
        error_cooldown: float = 15.0,
        active_window: float = 180.0,
    ) -> None:
        self.ha_source = ha_source
        self.spotify_client = spotify_client
        self.poll_interval_playing = poll_interval_playing
        self.poll_interval_paused = poll_interval_paused
        self.poll_interval_idle = poll_interval_idle
        self.quota_cooldown = quota_cooldown
        self.error_cooldown = error_cooldown
        self.active_window = active_window

        self._spotify_state = PlaybackState()
        self._spotify_available = False
        self._last_active_at = time.monotonic()
        self._fallback_until = 0.0
        self._fallback_reason = ""
        self._active_provider = "home_assistant"
        self._upcoming_artwork: tuple[str, ...] = ()
        self._queue_item = ""
        self._queue_enabled = True
        # Pushed by the laptop beside the matrix while it is connected.
        self._push_state: PlaybackState | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake_event = threading.Event()
        self._thread = threading.Thread(
            target=self._poll_loop, daemon=True, name="spotify-poll"
        )

        # Wake poller on Home Assistant state updates
        self.ha_source.on_update = self._on_ha_update
        self._user_on_hub_update: Callable[[HAState], None] | None = None
        self.ha_source.on_hub_update = self._on_ha_hub_update

    def _on_ha_update(self, _state: PlaybackState) -> None:
        self._wake_event.set()

    def _on_ha_hub_update(self, state: HAState) -> None:
        self._wake_event.set()
        if self._user_on_hub_update:
            try:
                self._user_on_hub_update(state)
            except Exception:
                pass

    def start(self) -> None:
        self.ha_source.start()
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._wake_event.set()
        self._thread.join(timeout=10)
        self.ha_source.close()

    @property
    def connected(self) -> bool:
        with self._lock:
            spotify_ok = self._spotify_available
        return spotify_ok or self.ha_source.connected

    @property
    def active_provider(self) -> str:
        now = time.monotonic()
        with self._lock:
            if now < self._fallback_until or not self._spotify_available:
                return "home_assistant"
            return "spotify"

    def _switch_provider(self, new_provider: str, reason: str = "") -> None:
        if self._active_provider != new_provider:
            self._active_provider = new_provider
            extra = f" ({reason})" if reason else ""
            print(
                f"[Hybrid] Switched active provider to {new_provider.upper()}{extra}",
                flush=True,
            )

    def apply_push(self, state: PlaybackState | None) -> None:
        """Take the laptop's player state; None when it stops or disconnects."""
        with self._lock:
            self._push_state = state
            if state is not None and state.playing:
                self._last_active_at = time.monotonic()
        self._wake_event.set()

    def _pushed_playing(self) -> bool:
        with self._lock:
            return self._push_state is not None and self._push_state.playing

    def snapshot(self) -> PlaybackState:
        now = time.monotonic()
        with self._lock:
            use_ha = now < self._fallback_until or not self._spotify_available
            spotify_state = self._spotify_state
            pushed = self._push_state
        if pushed is not None and pushed.playing:
            return pushed
        polled = self.ha_source.snapshot() if use_ha else spotify_state
        # A paused laptop keeps its cover unless something else is playing.
        if pushed is not None and not polled.playing:
            return pushed
        return polled

    def hub_state(self) -> HAState:
        return self.ha_source.hub_state()

    @property
    def on_hub_update(self) -> Callable[[HAState], None] | None:
        return self._user_on_hub_update

    @on_hub_update.setter
    def on_hub_update(self, cb: Callable[[HAState], None] | None) -> None:
        self._user_on_hub_update = cb

    def fetch_artwork(self, picture: str) -> Image.Image:
        return self.ha_source.fetch_artwork(picture)

    def upcoming_artwork(self) -> tuple[str, ...]:
        """Cover URLs of the next queued tracks, for ArtworkCache.prefetch."""
        with self._lock:
            if not self._spotify_available:
                return ()
            return self._upcoming_artwork

    def _refresh_queue(self, data: dict[str, Any] | None) -> None:
        """Look up the queue once per playing track. Rate limits propagate to
        the caller's fallback handling; any other failure only skips the
        lookup, and a missing scope disables it."""
        item = (data or {}).get("item") or {}
        item_key = str(item.get("uri") or item.get("id") or "")
        if (
            not self._queue_enabled
            or not (data or {}).get("is_playing")
            or not item_key
            or item_key == self._queue_item
        ):
            return
        from spotify_matrix_streamer import SpotifyQuotaExceeded, SpotifyRateLimited

        self._queue_item = item_key
        try:
            upcoming = upcoming_artwork(self.spotify_client.get_queue())
        except (SpotifyQuotaExceeded, SpotifyRateLimited):
            raise
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else 0
            if status in (401, 403):
                self._queue_enabled = False
                print(
                    f"[Spotify] Queue lookup refused (HTTP {status}); "
                    "cover prefetch disabled until the token grants "
                    "user-read-playback-state",
                    flush=True,
                )
            upcoming = ()
        except Exception as error:
            print(
                f"[Spotify] Queue lookup failed ({type(error).__name__})",
                flush=True,
            )
            upcoming = ()
        with self._lock:
            self._upcoming_artwork = upcoming

    def _vinyl_selected(self) -> bool:
        """True while the matrix is on and explicitly set to Spotify mode."""
        hub = self.hub_state()
        return (
            hub is not None
            and getattr(hub, "power", True)
            and getattr(hub, "mode", "Auto") == "Spotify"
        )

    def _should_poll_spotify(self) -> bool:
        """Poll Spotify only for a music mode. In Auto, poll only while Home
        Assistant shows something playing or playback stopped within
        active_window. The Spotify app's Web API quota is shared with Home
        Assistant's Spotify integration and music_director; idle polling in
        Auto exhausted it. Home Assistant still wakes the poller when playback
        starts, but its Spotify integration only polls every 30 s, so an
        explicitly selected Spotify mode keeps polling to start promptly."""
        hub = self.hub_state()
        if (
            hub is None
            or not getattr(hub, "power", True)
            or getattr(hub, "mode", "Auto") == "Off"
        ):
            return False
        if getattr(hub, "mode", "Auto") not in ("Spotify", "Auto"):
            return False
        if self._pushed_playing():
            return False  # the laptop reports this playback; save the quota
        if self._vinyl_selected():
            return True
        ha_snap = self.ha_source.snapshot()
        if ha_snap and getattr(ha_snap, "playing", False):
            return True
        return time.monotonic() - self._last_active_at < self.active_window

    def _ha_signature(self) -> tuple[str, str, bool]:
        """What an early poll reacts to: the track and play state in HA."""
        snap = self.ha_source.snapshot()
        if snap is None:
            return ("", "", False)
        return (
            str(getattr(snap, "title", "") or ""),
            str(getattr(snap, "artist", "") or ""),
            bool(getattr(snap, "playing", False)),
        )

    def _poll_once(self) -> float:
        """Poll Spotify once and return the delay until the next poll."""
        from spotify_matrix_streamer import SpotifyQuotaExceeded, SpotifyRateLimited

        try:
            data = self.spotify_client.get_currently_playing(
                retry_auth=True,
                raise_on_rate_limit=True,
                raise_on_error=True,
            )
            new_state = parse_spotify_state(data)
            now = time.monotonic()
            with self._lock:
                self._spotify_state = new_state
                self._spotify_available = True
                self._switch_provider("spotify")
                if new_state.playing:
                    self._last_active_at = now
            self._refresh_queue(data)

            if new_state.playing:
                # Poll again just after the track should end, so the next
                # track (and its prefetched cover) shows without waiting out
                # the regular interval.
                remaining = seconds_remaining(data)
                if remaining is not None:
                    return min(
                        self.poll_interval_playing,
                        max(MIN_TRACK_END_POLL, remaining + TRACK_END_SLACK),
                    )
                return self.poll_interval_playing
            elif self._vinyl_selected():
                # Spotify mode waits for playback to start or resume; Home
                # Assistant's 30 s poll is too slow to wake us for it.
                return self.poll_interval_playing
            elif new_state.available:
                if self.poll_interval_paused is not None:
                    return self.poll_interval_paused
                # If recently active (within active_window), poll at playing rate so resume is immediate
                if now - self._last_active_at < self.active_window:
                    return self.poll_interval_playing
                return min(
                    self.poll_interval_idle, max(2.5, self.poll_interval_playing * 2.0)
                )
            else:
                if now - self._last_active_at < 60.0:
                    return min(2.5, self.poll_interval_idle)
                return self.poll_interval_idle
        except SpotifyRateLimited as error:
            retry = max(error.retry_after, 1.0)
            with self._lock:
                self._fallback_until = time.monotonic() + retry
                self._fallback_reason = f"rate limited ({retry:g}s)"
                self._spotify_available = False
                self._switch_provider("home_assistant", self._fallback_reason)
            return retry
        except SpotifyQuotaExceeded:
            with self._lock:
                self._fallback_until = time.monotonic() + self.quota_cooldown
                self._fallback_reason = "quota exceeded"
                self._spotify_available = False
                self._switch_provider("home_assistant", self._fallback_reason)
            return self.quota_cooldown
        except Exception as error:
            with self._lock:
                self._fallback_until = time.monotonic() + self.error_cooldown
                self._fallback_reason = f"error ({type(error).__name__}: {error})"
                self._spotify_available = False
                self._switch_provider("home_assistant", self._fallback_reason)
            return self.error_cooldown

    def _poll_loop(self) -> None:
        next_poll = 0.0
        polled_signature: tuple[str, str, bool] | None = None
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                fallback_left = max(0.0, self._fallback_until - now)
            if fallback_left > 0:
                self._wake_event.wait(timeout=min(fallback_left, 1.0))
                self._wake_event.clear()
                continue

            if not self._should_poll_spotify():
                next_poll = 0.0
                self._wake_event.wait(timeout=30.0)
                self._wake_event.clear()
                continue

            # Wakes come with every HA update (positions, weather, hub
            # entities): poll early only when the track or play state moved.
            signature = self._ha_signature()
            if now >= next_poll or signature != polled_signature:
                polled_signature = signature
                next_poll = now + self._poll_once()
            self._wake_event.wait(timeout=max(0.0, next_poll - time.monotonic()))
            self._wake_event.clear()
