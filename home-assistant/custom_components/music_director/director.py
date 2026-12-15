"""Home Assistant side of music_director: watch the player, gather metadata,
decide a palette and LedFx effect once per track, and publish the result.

The LED strip is driven here through the LedFx API. Bulb areas are painted
by the shared music mode automation from sensor.music_director, so all
snapshot and Adaptive Lighting handling stays in Home Assistant YAML.

Each zone (the shared spaces, the bedroom) has its own Director with its
own player, LedFx instance, strips, areas and controls, publishing
sensor.music_director or sensor.music_director_<zone>. The zones share the
track cache, the playlists and the album pins.

The manual colour, album colour pins and the music brightness live here
and are set by the integration's lights (Music Mode Colour, Music Mode Pin)
and number (Music Mode Brightness).

Looked-up tracks are cached across restarts (trackcache.py). While a song
plays, the next song in Spotify's queue is looked up ahead, so the switch to
it only has to update LedFx.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from homeassistant.const import STATE_ON
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util.json import json_loads

from . import choreo, roomshow
from .metadata import (
    QueuedTrack,
    SongOverride,
    TrackInfo,
    apply_genres,
    apply_library,
    apply_reccobeats,
    deezer_album_id,
    deezer_genres,
    find_override,
    musicbrainz_artist,
    musicbrainz_genres,
    next_in_queue,
    normalize,
    reccobeats_by_id,
    same_track,
    spotify_track_id,
)
from .palette import (
    Palette,
    area_colors,
    chosen_palette,
    extract_palette,
    gradient,
    named_palette,
    neon_sign,
    solid_colour,
    spread_label,
    to_hex,
    triad,
    vibe_palette,
    with_intensity,
)
from .pins import KEEP, STORAGE_KEY, STORAGE_VERSION, Keep, PinStore
from .rules import (
    EFFECTS,
    MATRIX_COUNTERPARTS,
    MATRIX_EFFECTS,
    MATRIX_VINYL,
    choose_effect,
    classify,
    effect_config,
    intensity,
    tempo_level,
)
from .sections import (
    BLACKOUT,
    NORMAL,
    SECTION_BRIGHTNESS,
    SECTION_DRIVE,
    SECTION_INTENSITY,
    DropDetector,
    SectionTracker,
    bulb_brightness_pct,
)
from .sync import MAX_WINDOW_SECONDS, MIN_WINDOW_SECONDS, live_onsets
from .sync import align as align_timeline
from .trackcache import (
    CACHE_STORAGE_KEY,
    CACHE_STORAGE_VERSION,
    PLAYLIST_STORAGE_KEY,
    Entry,
    PlaylistSong,
    PlaylistStore,
    TrackCacheStore,
    flagged_songs,
    track_key,
)

_LOGGER = logging.getLogger(__name__)

DOMAIN = "music_director"
# hass.data key: every zone's Director, the shared spaces' first.
ZONES = f"{DOMAIN}_zones"
SENSOR = "sensor.music_director"
# Dispatcher signal for the light and number entities to refresh their state.
CONTROLS_UPDATED = f"{DOMAIN}_controls_updated"
MIN_BRIGHTNESS = 10
MAX_BRIGHTNESS = 100
DEFAULT_BRIGHTNESS = 70
RECCOBEATS_URL = "https://api.reccobeats.com/v1/audio-features"
MUSICBRAINZ_URL = "https://musicbrainz.org/ws/2/"
DEEZER_URL = "https://api.deezer.com/"
# MusicBrainz asks for one request a second and a User-Agent naming the client.
MUSICBRAINZ_SPACING = 1.1
API_HEADERS = {"User-Agent": "homelab-music-director/1.0"}
# Artist genres remembered between songs (MusicBrainz is slow and shared).
ARTIST_GENRES_KEPT = 4000
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=8)
# Room-show calls renew a one-second heartbeat; never let one stall the next.
ROOM_TIMEOUT = aiohttp.ClientTimeout(total=0.8)
# LedFx is on the LAN and answers in milliseconds; strip updates wait on each
# other, so a hung LedFx must not hold the queue for long.
LEDFX_TIMEOUT = aiohttp.ClientTimeout(total=3)
# The Spotify Web API quota is shared with Home Assistant's own polling: when
# Spotify lags the speaker, ask for at most one refresh per track change, and
# none within SPOTIFY_REFRESH_GAP seconds of the last or while Spotify is
# unavailable (it goes unavailable when rate limited).
SPOTIFY_RETRY_SECONDS = 1.5
SPOTIFY_REFRESH_GAP = 30.0
# The player's art can lag its title on a track change; try again before
# falling back to the vibe palette.
COVER_ATTEMPTS = 3
COVER_RETRY_SECONDS = 2.0
# A track that fell back to the vibe palette checks its cover again this
# long into the song, in case the art arrived late.
COVER_RECHECK_SECONDS = (8.0, 25.0)
ART_SIZE = 48
MAX_ART_BYTES = 5_000_000
SPOTIFY_QUEUE_URL = "https://api.spotify.com/v1/me/player/queue"
# How far into a song the next one is looked up: late enough to skip songs
# that are skipped straight away, early enough to finish before it ends.
PREPARE_DELAY_SECONDS = 15.0
# A song the timeline service is still analysing (202) is asked for again
# this often, at most this many times (it runs asked-for songs first).
TIMELINE_RETRY_SECONDS = 30.0
TIMELINE_ATTEMPTS = 12
# The service checks every queued path on the NAS before it answers: about
# 5,000 playlist songs take longer than HTTP_TIMEOUT.
QUEUE_TIMEOUT = aiohttp.ClientTimeout(total=120)
# Stem swells: each strip's LedFx brightness follows its stems between
# STEM_FLOOR (silent stems) and full, updated at most every
# STEM_UPDATE_SECONDS and only when it moves by STEM_STEP.
STEM_FLOOR = 0.55
STEM_UPDATE_SECONDS = 0.5
STEM_STEP = 0.04
# Playlist preparation: ReccoBeats takes up to 40 IDs a call, and a short
# pause per song keeps the library and Deezer well under their limits
# (MusicBrainz is spaced separately).
PREPARE_BATCH = 40
PREPARE_PAUSE_SECONDS = 0.2


@dataclass(frozen=True)
class OtherPlayer:
    """A zone's extra player: its audio delay, and whether its own LedFx
    (the laptop's) shows the look while it plays."""

    audio_delay: float = 0.0
    # The Director then publishes each strip's look (strip_looks) for that
    # LedFx to apply and leaves its own LedFx dark.
    external_ledfx: bool = False


@dataclass(frozen=True)
class StripProfile:
    effect_select: str
    default_effect: str | None = None
    gain: float = 1.0
    # Timeline stems whose loudness swells this strip (choreo.Follower.level).
    stems: tuple[str, ...] = ()
    # An LED matrix virtual: it plays the 2D counterpart of the strip's
    # effect (rules.MATRIX_COUNTERPARTS), published as matrix_looks for an
    # external_ledfx player's LedFx.
    matrix: bool = False


@dataclass(frozen=True)
class StripLook:
    auto_effect: str
    effect: str
    config: dict[str, Any]
    mode: str


@dataclass(frozen=True)
class DirectorConfig:
    player: str
    spotify: str
    enabled: str
    strips: dict[str, str]
    ledfx_url: str
    library_url: str
    areas: tuple[str, ...]
    effect_select: str
    transition_time: float
    profiles: dict[str, StripProfile] = field(default_factory=dict)
    overrides: tuple[SongOverride, ...] = ()
    # Seconds between the player's title change and the song being audible.
    audio_delay: float = 0.0
    # More players this zone follows (the laptop's pushed playback for the
    # bedroom). The first playing one in order, the main player first, is
    # the one followed.
    other_players: dict[str, OtherPlayer] = field(default_factory=dict)
    # The song-timeline service (docs/runbooks/song-timeline.md), or None.
    timeline_url: str | None = None
    # Playlists whose songs get the service's rich tier (a slower, cleaner
    # separation) for directed shows, by exact name.
    rich_playlists: tuple[str, ...] = ()
    # The Music Studio room-show player (roomshow.py), or None, and which
    # room output each LedFx virtual it can drive is.
    room_show_url: str | None = None
    room_outputs: dict[str, str] = field(default_factory=dict)
    # "" for the shared spaces; another zone's slug names its sensor,
    # controls and their dispatcher signal.
    zone: str = ""


@dataclass(frozen=True)
class Decision:
    title: str
    artist: str
    album: str
    info: TrackInfo
    # The cover or vibe palette, before any pin or section nudge.
    natural: Palette
    # natural, or the album's pin.
    auto_palette: Palette
    # auto_palette, or the manual colour.
    palette: Palette
    family: str
    outputs: dict[str, StripLook]
    # The track's intensity, 0 (calm) to 1 (intense), whatever the colour.
    level: float = 0.5
    # The effect chosen from the genre family (or a configured override).
    natural_effect: str = ""

    @property
    def primary(self) -> StripLook:
        return next(iter(self.outputs.values()))

    @property
    def effect(self) -> str:
        return self.primary.effect

    @property
    def manual(self) -> bool:
        return self.primary.mode == "manual"


def _track_key(state: State | None) -> str | None:
    if state is None or state.state != "playing":
        return None
    title = state.attributes.get("media_title")
    if not title:
        return None
    artist = state.attributes.get("media_artist") or ""
    album = state.attributes.get("media_album_name") or ""
    return track_key(artist, title, album)


def _playlist_track(track: Any) -> QueuedTrack:
    """A Music Assistant playlist track as the director looks it up."""
    album = getattr(track, "album", None)
    image = getattr(track, "image", None) or getattr(album, "image", None)
    spotify_id = next(
        (
            m.item_id
            for m in getattr(track, "provider_mappings", ())
            if m.provider_domain == "spotify"
        ),
        None,
    )
    return QueuedTrack(
        title=track.name,
        artist=", ".join(a.name for a in getattr(track, "artists", ()) or ()),
        album=getattr(album, "name", "") or "",
        spotify_id=spotify_id,
        duration=getattr(track, "duration", None) or None,
        art_url=getattr(image, "path", None)
        if image is not None and getattr(image, "remotely_accessible", False)
        else None,
    )


def _natural(entry: Entry) -> tuple[Palette, str, float]:
    """A cached track's automatic palette (its cover's, else genre and
    mood), effect family and intensity, before any pin."""
    info = entry.info
    features = info.features()
    family = classify(features)
    level = intensity(features, family)
    if entry.cover:
        return with_intensity(entry.cover, level), family, level
    palette = vibe_palette(
        info.genres, info.energy, info.valence, tempo_level(info.bpm), level
    )
    return palette, family, level


def _decode_pixels(data: bytes) -> list[tuple[int, int, int]]:
    from PIL import Image  # Home Assistant ships Pillow; import off the event loop.

    with Image.open(io.BytesIO(data)) as image:
        raw = image.convert("RGB").resize((ART_SIZE, ART_SIZE)).tobytes()
    return [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 3)]


def _cover_palette(data: bytes) -> Palette | None:
    return extract_palette(_decode_pixels(data))


class Director:
    def __init__(
        self,
        hass: HomeAssistant,
        config: DirectorConfig,
        *,
        tracks: TrackCacheStore | None = None,
        playlists: PlaylistStore | None = None,
        pins: PinStore | None = None,
    ) -> None:
        self.hass = hass
        self.config = config
        zone = config.zone
        self.sensor = f"{SENSOR}_{zone}" if zone else SENSOR
        self.signal = f"{CONTROLS_UPDATED}_{zone}" if zone else CONTROLS_UPDATED
        self._zone_label = zone.replace("_", " ").title()
        self.friendly_name = f"Music Director {self._zone_label}".strip()
        # Every zone's Director, this one included: a pin changes them all.
        self.zones: list[Director] = [self]
        self._session = async_get_clientsession(hass)
        self.tracks = tracks or TrackCacheStore(
            Store(hass, CACHE_STORAGE_VERSION, CACHE_STORAGE_KEY)
        )
        self.playlists = playlists or PlaylistStore(
            Store(hass, CACHE_STORAGE_VERSION, PLAYLIST_STORAGE_KEY)
        )
        # The configured overrides that set an effect (colours come from pins).
        self._effect_overrides = tuple(o for o in config.overrides if o.effect)
        self._prepare_task: asyncio.Task[None] | None = None
        self._prepare_run: asyncio.Task[None] | None = None
        # The next song, looked up ahead ("Artist - Title"), for the dashboard.
        self.next_ready: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._recheck_task: asyncio.Task[None] | None = None
        self._track_key: str | None = None
        self._last_effect: str | None = None
        self._decision: Decision | None = None
        # The decision LedFx last accepted, so updates PUT in place only
        # while that effect is running and skip LedFx when nothing changed.
        # Every strip request holds the lock, so they land in order.
        self._sent: dict[str, Decision] = {}
        self._strip_lock = asyncio.Lock()
        self._transition_set: set[str] = set()
        self._spotify_refreshed = 0.0
        # Why the last track had no Spotify ID, for the dashboard.
        self.spotify_status = "ok"
        # ok, unreachable or error: LedFx's API and audio feed, for the
        # Music Mode device alert.
        self.ledfx_status = "ok"
        self._ledfx_errors: dict[str, str] = {}
        self._audio_connected = True
        # Chosen colour (Music Mode Colour light on), or None for Auto.
        self.manual_rgb: tuple[int, int, int] | None = None
        self.brightness_pct = DEFAULT_BRIGHTNESS
        self.pins = pins or PinStore(Store(hass, STORAGE_VERSION, STORAGE_KEY))
        # Live song sections from LedFx's audio (sections.py).
        self.sections = SectionTracker()
        # Drops in the live audio flash the strip (Music Mode Drop Flash).
        self.drops = DropDetector()
        self.drop_flash = True
        self.drop_flash_count = 0
        # The last flash published for an external_ledfx player's LedFx and
        # its sequence number, which rises once per flash.
        self.flash_seq = 0
        self.flash_tools: dict[str, dict[str, Any]] = {}
        self._strip_profiles = {
            virtual: config.profiles.get(virtual, StripProfile(config.effect_select))
            for virtual in config.strips.values()
        }
        self._effect_selects = {
            profile.effect_select for profile in self._strip_profiles.values()
        }
        self._flash_task: asyncio.Task[bool] | None = None
        self.section = NORMAL
        self._audio_task: asyncio.Task[None] | None = None
        # The playing song's timeline (song-timeline service), followed by
        # matching LedFx's live loudness; None keeps the reactive trackers.
        self.follower: choreo.Follower | None = None
        self.timeline_status = "off" if config.timeline_url is None else "none"
        self._timeline_task: asyncio.Task[None] | None = None
        self._align_task: asyncio.Task[None] | None = None
        self._audio_samples: deque[tuple[float, float]] = deque(
            maxlen=int(MAX_WINDOW_SECONDS * 70)
        )
        # Monotonic time the song became audible: song time 0 if it started
        # from the top.
        self._song_start = time.monotonic()
        # The neon sign goes dark through a drop's build-up bar.
        self._sign_hold = False
        # Timeline state: the section's label (its colour), whether someone
        # is singing (None: unknown), the next song's colours in a song's
        # last seconds, and the strip brightness last sent for stem swells.
        self.section_label = ""
        self.vocals: bool | None = None
        self._blend: Palette | None = None
        self._next_key: str | None = None
        self._stem_sent: dict[str, float] = {}
        self._stem_checked = 0.0
        # Music Mode LedFx Manual: leave LedFx to the user while it is on.
        self.ledfx_manual = False
        # The followed player, and whether its own LedFx shows the look.
        self.followed = config.player
        self.external_ledfx = False
        # Music Room Shows: off until the room is commissioned. While a show
        # runs, the player drives the covered strips and LedFx stands aside.
        self.room_shows = False
        self.room_show_active = False
        self.room_show_status = "off"
        self._show_id: str | None = None
        self._room_task: asyncio.Task[None] | None = None
        self._room_failures = 0
        self._room_refusal = ""

    def entity_name(self, name: str) -> str:
        """A control's name: "Music Mode Colour", "Bedroom Music Mode Colour"."""
        return f"{self._zone_label} {name}" if self._zone_label else name

    def unique_id(self, unique_id: str) -> str:
        return f"{unique_id}_{self.config.zone}" if self.config.zone else unique_id

    @callback
    def async_start(self) -> None:
        async_track_state_change_event(
            self.hass,
            [
                self.config.player,
                *self.config.other_players,
                self.config.enabled,
                *self.config.strips,
                *self._effect_selects,
            ],
            self._on_change,
        )
        if self._is_on(self.config.enabled):
            self.schedule(force=True)
            self._start_audio()
        if self.config.room_show_url is not None:
            self._room_task = self.hass.async_create_background_task(
                self._room_loop(), "music_director room show"
            )

    def _start_audio(self) -> None:
        if self._audio_task is None or self._audio_task.done():
            self._audio_task = self.hass.async_create_background_task(
                self._listen_audio(), "music_director audio sections"
            )

    def _stop_audio(self) -> None:
        if self._audio_task is not None and not self._audio_task.done():
            self._audio_task.cancel()
        self._audio_task = None

    async def _listen_audio(self) -> None:
        """Follow LedFx's live melbank loudness and turn sustained changes
        into song sections. Reconnects while Music Mode is on."""
        url = self.config.ledfx_url.replace("http", "ws", 1) + "/api/websocket"
        while True:
            try:
                async with self._session.ws_connect(url, heartbeat=30) as ws:
                    self._set_audio_connected(True)
                    await ws.send_json(
                        {
                            "id": 1,
                            "type": "subscribe_event",
                            "event_type": "graph_update",
                        }
                    )
                    graph = None
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        data = msg.json(loads=json_loads)
                        if data.get("event_type") != "graph_update":
                            continue
                        graph = graph or data.get("graph_id")
                        if data.get("graph_id") != graph:
                            continue
                        level = sum(float(v) for v in data.get("melbank") or ())
                        now = time.monotonic()
                        self._audio_samples.append((now, level))
                        if self._follow(now):
                            continue
                        changed = self.sections.add(level, now)
                        if changed is not None:
                            self._set_section(changed)
                        if self.drops.add(level, now):
                            self._flash()
                # LedFx closed the feed (it restarts this way).
                self._set_audio_connected(False)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - keep listening
                _LOGGER.debug("LedFx audio feed: %s", type(error).__name__)
                self._set_audio_connected(False)
            await asyncio.sleep(10)

    @callback
    def set_drop_flash(self, enabled: bool) -> None:
        self.drop_flash = enabled
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def _flash(self, *, preview: bool = False) -> bool:
        decision = self._decision
        if (
            not self.drop_flash
            or self.ledfx_manual
            or decision is None
            or (not preview and not decision.title)
            or not self._is_on(self.config.enabled)
            or not (
                self._active_strips()
                if self.external_ledfx
                else any(
                    self._running(virtual, decision)
                    for virtual in self._active_strips()
                )
            )
            or (self._flash_task is not None and not self._flash_task.done())
        ):
            return False
        self._flash_task = self.hass.async_create_task(
            self._run_flash(decision, preview)
        )
        return True

    async def preview_drop(self) -> bool:
        if not self._flash(preview=True):
            return False
        task = self._flash_task
        assert task is not None
        return await task

    def _flash_tool(self, virtual: str, look: StripLook) -> tuple[int, dict[str, Any]]:
        """The flash's length in ms and its LedFx oneshot tool payload, for
        POST /api/virtuals_tools/<virtual>."""
        gain = self._strip_profiles[virtual].gain
        # The counter stays softer and takes longer to settle.
        ramp, hold, fade = (90, 200, 850) if gain < 1 else (50, 140, 500)
        return ramp + hold + fade, {
            "tool": "oneshot",
            "color": look.config["background_color"],
            "ramp": ramp,
            "hold": hold,
            "fade": fade,
            "brightness": min(gain, look.config["brightness"] * 1.4),
        }

    async def _run_flash(self, start: Decision, preview: bool) -> bool:
        """Ask LedFx to blend a short accent over the running pixels."""
        duration = 0
        try:
            async with self._strip_lock:
                if (
                    self._decision is None
                    or not self._same_track(start, self._decision)
                    or not self._is_on(self.config.enabled)
                    or not self.drop_flash
                    or self.ledfx_manual
                ):
                    return False
                if self.external_ledfx:
                    # The player's own LedFx runs the looks: publish the
                    # flash for it (the flash attribute) instead.
                    tools = {
                        virtual: self._flash_tool(
                            virtual, self._decision.outputs[virtual]
                        )
                        for virtual in self._active_strips()
                    }
                    duration = max((length for length, _ in tools.values()), default=0)
                    if duration:
                        self.flash_seq += 1
                        self.flash_tools = {
                            virtual: payload for virtual, (_, payload) in tools.items()
                        }
                        self._publish(self._decision)
                else:
                    taps = []
                    for virtual in self._active_strips():
                        if not self._running(virtual, self._decision):
                            continue
                        length, payload = self._flash_tool(
                            virtual, self._sent[virtual].outputs[virtual]
                        )
                        taps.append(
                            (length, self._ledfx(virtual, "POST", payload, tool=True))
                        )
                    results = await asyncio.gather(*(request for _, request in taps))
                    duration = max(
                        (
                            length
                            for (length, _), ok in zip(taps, results, strict=True)
                            if ok
                        ),
                        default=0,
                    )
                if duration and not preview and self._decision is not None:
                    self.drop_flash_count += 1
                    self._publish(self._decision)
            if duration:
                # Prevent another preview from stacking on top of this envelope.
                await asyncio.sleep(duration / 1000)
            return duration > 0
        finally:
            self._flash_task = None

    @callback
    def _set_audio_connected(self, connected: bool) -> None:
        self._audio_connected = connected
        if connected:
            # The API could have restarted while the feed was down.
            self._ledfx_errors.clear()
        self._update_ledfx_status()

    @callback
    def _set_output_status(self, virtual: str, status: str) -> None:
        if status == "ok":
            self._ledfx_errors.pop(virtual, None)
        else:
            self._ledfx_errors[virtual] = status
        self._update_ledfx_status()

    @callback
    def _update_ledfx_status(self) -> None:
        if not self._audio_connected or "unreachable" in self._ledfx_errors.values():
            self._set_ledfx_status("unreachable")
        else:
            self._set_ledfx_status("error" if self._ledfx_errors else "ok")

    @callback
    def _set_ledfx_status(self, status: str) -> None:
        if status == self.ledfx_status:
            return
        was_reachable = self.ledfx_status != "unreachable"
        self.ledfx_status = status
        if status == "ok":
            _LOGGER.info("LedFx is back")
        else:
            _LOGGER.warning("LedFx is %s", status)
        if self._decision is None or not self._is_on(self.config.enabled):
            return
        if status == "ok" and not was_reachable:
            # A restarted LedFx runs no effect: start it again.
            self._sent.clear()
            self._reapply()
        else:
            self._publish(self._decision)

    @callback
    def _set_section(self, section: str) -> None:
        self.section = section
        _LOGGER.debug("Song section: %s", section)
        self._reapply()

    def _drop_timeline(self) -> None:
        for task in (self._timeline_task, self._align_task):
            if task is not None and not task.done():
                task.cancel()
        self._timeline_task = self._align_task = None
        self.follower = None
        # The room loop releases a running show on its next step.
        self._room_failures = 0
        self._room_refusal = ""
        self._show_id = None
        self._sign_hold = False
        self.section_label = ""
        self.vocals = None
        self._blend = None
        self._stem_sent = {}
        if self.config.timeline_url is not None:
            self.timeline_status = "none"

    def _start_timeline(self, key: str, decision: Decision) -> None:
        if self.config.timeline_url is None:
            return
        path = decision.info.library_path
        if not path:
            self.timeline_status = "not in library"
            return
        self._timeline_task = self.hass.async_create_background_task(
            self._fetch_timeline(key, path), "music_director timeline"
        )

    async def _timeline(self, path: str) -> tuple[int, Any]:
        """(HTTP status, body) for a library path; 0 when unreachable."""
        assert self.config.timeline_url is not None
        try:
            async with self._session.get(
                f"{self.config.timeline_url}/timeline",
                params={"path": path},
                timeout=HTTP_TIMEOUT,
            ) as response:
                body = await response.json(content_type=None)
                return response.status, body
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            _LOGGER.debug("Timeline lookup failed: %s", type(error).__name__)
            return 0, None

    async def _fetch_timeline(self, key: str, path: str) -> None:
        """Fetch the song's timeline, waiting while the service analyses it
        (it puts asked-for songs first)."""
        for _ in range(TIMELINE_ATTEMPTS):
            status, body = await self._timeline(path)
            if self._track_key != key:
                return
            if status == 200 and isinstance(body, dict):
                neon = self._decision is not None and neon_sign(self._decision.palette)
                self.follower = choreo.Follower(body, neon)
                self.timeline_status = "syncing"
                _LOGGER.info("Timeline for %s", key.replace("\n", " - "))
                if self.config.room_show_url is not None:
                    show = await self._room_lookup(body)
                    if self._track_key == key:
                        self._show_id = show
                break
            self.timeline_status = {202: "analysing", 404: "not in library"}.get(
                status, "unavailable"
            )
            if status != 202:
                break
            if self._decision is not None:
                self._publish(self._decision)
            await asyncio.sleep(TIMELINE_RETRY_SECONDS)
        if self._decision is not None:
            self._publish(self._decision)

    def _follow(self, now: float) -> bool:
        """Run the timeline's due cues; False while there is no aligned
        timeline, so the reactive trackers carry on."""
        follower = self.follower
        if follower is None:
            return False
        if (
            now - self._song_start >= MIN_WINDOW_SECONDS
            and follower.wants_check(now)
            and (self._align_task is None or self._align_task.done())
        ):
            self._align_task = self.hass.async_create_background_task(
                self._align(follower, now), "music_director timeline sync"
            )
        if not follower.aligned:
            return False
        for cue in follower.step(now):
            self._cue(cue)
        self._swell(follower, now)
        return True

    async def _align(self, follower: choreo.Follower, now: float) -> None:
        # The last MAX_WINDOW_SECONDS of this song (at least MIN_WINDOW_SECONDS,
        # which _follow waits for).
        start = max(self._song_start, now - MAX_WINDOW_SECONDS)
        samples = [s for s in self._audio_samples if s[0] >= start]
        onsets = live_onsets(samples, start, now)
        found = await self.hass.async_add_executor_job(
            align_timeline, follower.envelope, onsets, start - self._song_start
        )
        if follower is not self.follower:
            return
        was = follower.aligned
        follower.checked_at(now, start, found)
        if follower.aligned != was:
            self.timeline_status = "synced" if follower.aligned else "syncing"
            if not follower.aligned:
                # Back to reacting: restart its baselines from here.
                self.sections.reset(time.monotonic())
                self.drops.reset(time.monotonic())
            if self._decision is not None:
                self._publish(self._decision)

    def _cue(self, cue: choreo.Cue) -> None:
        if cue.kind in (choreo.SIGN_OFF, choreo.SIGN_ON, choreo.VOCALS):
            if cue.kind == choreo.VOCALS:
                self.vocals = cue.on
            else:
                self._sign_hold = cue.kind == choreo.SIGN_OFF
            if self._decision is not None:
                self._publish(self._decision)
            return
        if cue.kind == choreo.BLEND:
            self._start_blend()
            return
        relabelled = cue.kind in (choreo.SECTION, choreo.HIT) and (
            cue.label != self.section_label
        )
        if relabelled:
            self.section_label = cue.label
        if cue.section != self.section:
            self._set_section(cue.section)
        elif relabelled:
            self._reapply()
        if cue.kind in (choreo.DROP, choreo.HIT):
            # A drop, or the downbeat after a break: everything hits.
            self._flash()

    def _start_blend(self) -> None:
        """Take on the next song's colours for the last seconds of this one,
        so the change of song does not jump. Needs the next song's cover in
        the cache; chosen colours hold."""
        if self._next_key is None or self.manual_rgb:
            return
        entry = self.tracks.cache.find(self._next_key)
        if entry is None or entry.cover is None:
            return
        self._blend, _, _ = _natural(entry)
        self.section_label = ""
        self._reapply()

    def _swell(self, follower: choreo.Follower, now: float) -> None:
        """Each strip's brightness follows its own stems."""
        if now - self._stem_checked < STEM_UPDATE_SECONDS:
            return
        self._stem_checked = now
        decision = self._decision
        if (
            decision is None
            or self.ledfx_manual
            or self.external_ledfx
            or self.section == BLACKOUT
        ):
            return
        for virtual in self._active_strips():
            profile = self._strip_profiles.get(virtual)
            level = follower.level(now, profile.stems) if profile else None
            if level is None or not self._running(virtual, decision):
                continue
            look = decision.outputs[virtual]
            base = float(look.config.get("brightness", 1.0))
            target = round(base * (STEM_FLOOR + (1 - STEM_FLOOR) * level), 3)
            if abs(target - self._stem_sent.get(virtual, -1.0)) < STEM_STEP:
                continue
            self._stem_sent[virtual] = target
            self.hass.async_create_task(self._send_swell(virtual, decision, target))

    async def _send_swell(
        self, virtual: str, decision: Decision, target: float
    ) -> None:
        async with self._strip_lock:
            if self._decision is not decision or not self._running(virtual, decision):
                return
            look = decision.outputs[virtual]
            await self._ledfx(
                virtual, "PUT", {"type": look.effect, "config": {"brightness": target}}
            )

    def _is_on(self, entity_id: str) -> bool:
        state = self.hass.states.get(entity_id)
        return state is not None and state.state == STATE_ON

    @callback
    def _on_change(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        new_state = event.data["new_state"]
        if entity_id == self.config.enabled:
            if new_state is not None and new_state.state == STATE_ON:
                self.schedule(force=True)
                self._start_audio()
            else:
                self._stop_audio()
                self._cancel()
                self._cancel_prepare()
                self._cancel_recheck()
                if self._flash_task is not None:
                    self._flash_task.cancel()
                self.hass.async_create_task(self._stop())
            return
        if not self._is_on(self.config.enabled):
            return
        if entity_id in self._effect_selects:
            for virtual in list(self._sent):
                if self._vinyl(virtual):
                    self.hass.async_create_task(self._clear_strip(virtual))
            self._reapply()
            return
        if entity_id in self.config.strips:
            virtual = self.config.strips[entity_id]
            if new_state is not None and new_state.state == STATE_ON:
                self.hass.async_create_task(self._strip_on(entity_id, virtual))
            else:
                self.hass.async_create_task(self._clear_strip(virtual))
            return
        key = _track_key(new_state)
        if key is not None and key != self._track_key:
            self.schedule(force=False)

    @callback
    def _reapply(self) -> None:
        """Recompose the current track's decision after a manual control
        changed, without fetching anything again."""
        if self._decision is not None and self._is_on(self.config.enabled):
            self.hass.async_create_task(self._apply(self._recompose(self._decision)))

    @callback
    def set_colour(self, rgb: tuple[int, int, int] | None) -> None:
        """Hold a chosen colour on every light, or None to go back to Auto."""
        self.manual_rgb = rgb
        async_dispatcher_send(self.hass, self.signal)
        self._reapply()

    @property
    def current_track(self) -> Decision | None:
        """The playing track's decision, or None when idle."""
        decision = self._decision
        return decision if decision is not None and decision.title else None

    def current_pin(self) -> str | None:
        """The current track's pinned colour (a name or #rrggbb), or None."""
        track = self.current_track
        if track is None:
            return None
        pin = self.pins.pins.find(track.title, track.artist, track.album)
        return pin.color if pin else None

    def current_pinned_effect(self) -> str | None:
        """The current track's pinned effect, or None."""
        track = self.current_track
        if track is None:
            return None
        pin = self.pins.pins.find(track.title, track.artist, track.album)
        return pin.effect if pin and pin.effect in EFFECTS else None

    @callback
    def set_effect_pin(self, effect: str | None) -> None:
        """Pin an effect to the current track's album, or None to unpin it so
        the album goes back to the automatic effect."""
        track = self.current_track
        if track is None:
            return
        self.pin_song(track.title, track.artist, track.album, effect=effect)

    def showing_rgb(self) -> tuple[int, int, int] | None:
        """The colour the strip shows for the current track."""
        track = self.current_track
        return solid_colour(track.palette) if track else None

    @callback
    def set_pin(self, rgb: tuple[int, int, int] | None) -> None:
        """Pin a colour to the current track's album, or None to unpin it so
        the album goes back to automatic colours."""
        track = self.current_track
        if track is None:
            return
        self.pin_song(
            track.title,
            track.artist,
            track.album,
            colour=None if rgb is None else to_hex(rgb),
        )

    @callback
    def set_ledfx_manual(self, manual: bool) -> None:
        """Hand LedFx to the user, or take it back and resend the look."""
        if manual == self.ledfx_manual:
            return
        self.ledfx_manual = manual
        if self._flash_task is not None:
            self._flash_task.cancel()
        # LedFx state is unknown after manual control: resend in full.
        self._sent.clear()
        self._transition_set.clear()
        async_dispatcher_send(self.hass, self.signal)
        if not manual:
            self._reapply()
        elif self._decision is not None and self._is_on(self.config.enabled):
            self._publish(self._decision)

    @callback
    def set_brightness(self, pct: int) -> None:
        self.brightness_pct = min(MAX_BRIGHTNESS, max(MIN_BRIGHTNESS, pct))
        async_dispatcher_send(self.hass, self.signal)
        self._reapply()

    def _cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    def _cancel_recheck(self) -> None:
        if self._recheck_task is not None and not self._recheck_task.done():
            self._recheck_task.cancel()
        self._recheck_task = None

    def _cancel_prepare(self) -> None:
        if self._prepare_task is not None and not self._prepare_task.done():
            self._prepare_task.cancel()
        self._prepare_task = None

    @callback
    def schedule(self, force: bool) -> None:
        self._cancel()
        self._task = self.hass.async_create_task(self._run(force))

    def _strip_look(
        self,
        profile: StripProfile,
        palette: Palette,
        info: TrackInfo,
        natural_effect: str,
        pinned_effect: str | None,
    ) -> StripLook:
        state = self.hass.states.get(profile.effect_select)
        option = (state.state if state else "").strip().lower().replace(" ", "_")
        default = (
            natural_effect
            if option == "track_auto"
            else profile.default_effect or natural_effect
        )
        auto = pinned_effect or default
        choices = EFFECTS
        if profile.matrix:
            auto = MATRIX_COUNTERPARTS[auto]
            choices = MATRIX_EFFECTS
        effect = option if option in choices else auto
        mode = "manual" if option in choices else "pinned" if pinned_effect else "auto"
        drive = SECTION_DRIVE[self.section]
        features = info.features()
        config = effect_config(effect, palette, features, drive)
        accent = triad(palette)[2]
        config.update(
            brightness=round(
                self.brightness_pct
                / 100
                * SECTION_BRIGHTNESS[self.section]
                * profile.gain,
                3,
            ),
            background_color=to_hex(accent),
            background_brightness=0.07 if effect == "blade_power_plus" else 0.0,
        )
        if effect == "blade_power_plus":
            config.update(frequency_range="Beat", mirror=False, multiplier=0.6 + drive)
        elif effect == "gradient":
            config.update(mirror=False, gradient_roll=0.8, speed=1.5 + 4 * drive)
        elif effect == "equalizer2d":
            # The matrix's look from before Music Mode drove it.
            config.update(bands=64, center=True, frequency_range="Lows (beat+bass)")
        return StripLook(auto, effect, config, mode)

    def _colour_override(self) -> Palette | None:
        """The Music Mode Colour light's palette, or None for Auto."""
        return chosen_palette(self.manual_rgb) if self.manual_rgb else None

    def _compose(
        self,
        title: str,
        artist: str,
        album: str,
        info: TrackInfo,
        natural: Palette,
        family: str,
        natural_effect: str,
        level: float,
    ) -> Decision:
        # Sections nudge the automatic colours' vividness; chosen colours
        # (pins, the manual colour) stay as picked. The Decision keeps the
        # un-nudged palette, so recomposing never stacks the nudge.
        coloured = (
            self._blend
            if self._blend is not None
            else choreo.section_variant(natural, self.section_label)
        )
        sectioned = with_intensity(
            coloured, natural.intensity + SECTION_INTENSITY[self.section]
        )
        pin = self.pins.pins.find(title, artist, album) if title else None
        pinned = named_palette(pin.color, "override") if pin and pin.color else None
        auto_palette = pinned or sectioned
        palette = self._colour_override() or auto_palette
        configured = find_override(self._effect_overrides, title, artist, album)
        pinned_effect = (pin.effect if pin and pin.effect in EFFECTS else None) or (
            configured.effect if configured else None
        )
        outputs = {
            virtual: self._strip_look(
                profile, palette, info, natural_effect, pinned_effect
            )
            for virtual, profile in self._strip_profiles.items()
        }
        return Decision(
            title,
            artist,
            album,
            info,
            natural,
            auto_palette,
            palette,
            family,
            outputs,
            level,
            natural_effect,
        )

    def _recompose(self, decision: Decision) -> Decision:
        return self._compose(
            decision.title,
            decision.artist,
            decision.album,
            decision.info,
            decision.natural,
            decision.family,
            decision.natural_effect,
            decision.level,
        )

    async def _apply(self, decision: Decision) -> None:
        if not self._is_on(self.config.enabled):
            # A late cover check or flash must not bring the sensor or the
            # strip back after Music Mode ended.
            return
        self._decision = decision
        self._publish(decision)
        # The pin light follows the playing track.
        async_dispatcher_send(self.hass, self.signal)
        # One strip update at a time, newest last: slider drags and the
        # colour light's brightness-then-colour calls overlap otherwise, and
        # an older request landing last left the strip on stale settings.
        async with self._strip_lock:
            if self._decision is not decision:
                # A newer decision is queued behind this one.
                return
            # LedFx Manual: the user drives LedFx; the bulbs still follow.
            if not self._is_on(self.config.enabled) or self.ledfx_manual:
                return
            if self.external_ledfx:
                # The player's own LedFx shows strip_looks and matrix_looks:
                # stop this LedFx's streams so the two never fight.
                for virtual in list(self._sent):
                    self._sent.pop(virtual, None)
                    await self._ledfx(virtual, "DELETE")
                return
            for virtual in self._active_strips():
                await self._send(virtual, decision)

    def _active_strips(self) -> list[str]:
        """The strips LedFx drives: taking part, not paused for the matrix's
        vinyl and not handed to a running room show."""
        return [
            virtual
            for virtual in self._taking_part()
            if not (self.room_show_active and virtual in self.config.room_outputs)
        ]

    def _taking_part(self) -> list[str]:
        return [
            virtual
            for toggle, virtual in self.config.strips.items()
            if self._is_on(toggle) and not self._vinyl(virtual)
        ]

    def _vinyl(self, virtual: str) -> bool:
        """Whether the matrix's effect select pauses LedFx for its own
        Spotify vinyl."""
        profile = self._strip_profiles[virtual]
        if not profile.matrix:
            return False
        state = self.hass.states.get(profile.effect_select)
        option = (state.state if state else "").strip().lower().replace(" ", "_")
        return option == MATRIX_VINYL

    def _is_matrix(self, virtual: str) -> bool:
        return self._strip_profiles[virtual].matrix

    @staticmethod
    def _same_track(left: Decision, right: Decision) -> bool:
        return (left.artist, left.title, left.album) == (
            right.artist,
            right.title,
            right.album,
        )

    def _running(self, virtual: str, decision: Decision) -> bool:
        """Whether LedFx runs this output's effect for the same track."""
        sent = self._sent.get(virtual)
        return (
            sent is not None
            and self._same_track(sent, decision)
            and sent.outputs[virtual].effect == decision.outputs[virtual].effect
        )

    async def _send(self, virtual: str, decision: Decision) -> None:
        """Bring the strip to decision. Call with the strip lock held."""
        look = decision.outputs[virtual]
        sent = self._sent.get(virtual)
        if sent is not None and self._running(virtual, decision):
            previous = sent.outputs[virtual].config
            changes = {
                key: value
                for key, value in look.config.items()
                if previous.get(key) != value
            }
            if not changes:
                return
            if await self._ledfx(
                virtual, "PUT", {"type": look.effect, "config": changes}
            ):
                self._sent[virtual] = decision
                return
            if self._ledfx_errors.get(virtual) != "error":
                return
        if await self._ledfx(
            virtual, "POST", {"type": look.effect, "config": look.config}
        ):
            self._sent[virtual] = decision
        else:
            self._sent.pop(virtual, None)

    async def _strip_on(self, toggle: str, virtual: str) -> None:
        async with self._strip_lock:
            decision = self._decision
            if (
                decision is not None
                and self._is_on(self.config.enabled)
                and self._is_on(toggle)
                and virtual in self._active_strips()
                and not self.ledfx_manual
                and not self.external_ledfx
            ):
                await self._send(virtual, decision)

    def _player(self) -> tuple[State | None, float]:
        """The followed player's state and audio delay: the first playing one,
        the main player first, else the main player."""
        players = {self.config.player: OtherPlayer(self.config.audio_delay)}
        players.update(self.config.other_players)
        for entity_id, profile in players.items():
            state = self.hass.states.get(entity_id)
            if _track_key(state) is not None:
                return state, profile.audio_delay
        return self.hass.states.get(self.config.player), self.config.audio_delay

    def _external(self, player: State | None) -> bool:
        """Whether that player's own LedFx shows the look."""
        profile = self.config.other_players.get(player.entity_id) if player else None
        return profile is not None and profile.external_ledfx

    async def _run(self, force: bool) -> None:
        # The player's title changes when the next song starts decoding; the
        # soundbar plays it about audio_delay seconds later.
        observed = time.monotonic()
        new_track = False
        player, audio_delay = self._player()
        key = _track_key(player)
        if key is None:
            if self._decision is not None and not force:
                return
            decision = self._idle_decision()
            self._track_key = None
            self.external_ledfx = False
            self.followed = self.config.player
        else:
            if key == self._track_key and not force:
                return
            new_track = key != self._track_key
            if new_track:
                # Restart the trackers now, so the old song's audio cannot
                # move the section or flash while this one is looked up.
                self.sections.reset(observed)
                self.drops.reset(observed)
                self.section = NORMAL
                self.next_ready = None
                self._drop_timeline()
            self._track_key = key
            assert player is not None
            self.external_ledfx = self._external(player)
            self.followed = player.entity_id
            decision = await self._decide(player, key)
        if new_track:
            # Hold the new song's look until it is audible (a newer track or
            # Music Mode turning off cancels this task), then start its
            # loudness baseline from there.
            hold = audio_delay - (time.monotonic() - observed)
            if hold > 0:
                await asyncio.sleep(hold)
            self.sections.reset(time.monotonic())
            self.drops.reset(time.monotonic())
            self._song_start = time.monotonic()
            self._audio_samples.clear()
        # Repeat avoidance follows the automatic choice, not the override.
        self._last_effect = decision.natural_effect
        await self._apply(decision)
        for virtual in self.config.strips.values():
            # After the first look is out: the crossfade only matters from
            # the next effect on, and LedFx being down must not delay it.
            if virtual not in self._transition_set and await self._ensure_transition(
                virtual
            ):
                self._transition_set.add(virtual)
        if key is not None and decision.natural.source != "cover":
            self._cancel_recheck()
            self._recheck_task = self.hass.async_create_task(self._recheck_cover(key))
        if key is not None and new_track:
            self._start_timeline(key, decision)
            self._cancel_prepare()
            self._prepare_task = self.hass.async_create_background_task(
                self._prepare_next(key), "music_director next track"
            )

    async def _recheck_cover(self, key: str) -> None:
        """Use the cover after all if its art arrives while the track plays."""
        for delay in COVER_RECHECK_SECONDS:
            await asyncio.sleep(delay)
            decision = self._decision
            if (
                self._track_key != key
                or decision is None
                or decision.natural.source == "cover"
            ):
                return
            cover = await self._cover_for(key)
            if cover is None:
                continue
            if self._track_key != key:
                return
            self.tracks.put(key, Entry(decision.info, cover))
            _LOGGER.info("Late cover colour for %s", key.replace("\n", " - "))
            await self._apply(
                self._compose(
                    decision.title,
                    decision.artist,
                    decision.album,
                    decision.info,
                    with_intensity(cover, decision.level),
                    decision.family,
                    decision.natural_effect,
                    decision.level,
                )
            )
            return

    async def _prepare_next(self, key: str) -> None:
        """Look up the next song in Spotify's queue while this one plays,
        so its info and cover colours are cached when it starts."""
        await asyncio.sleep(PREPARE_DELAY_SECONDS)
        if self._track_key != key or not self._is_on(self.config.enabled):
            return
        artist, title, _ = key.split("\n", 2)
        queued = next_in_queue(await self._spotify_queue(), title, artist)
        if queued is None:
            return
        next_key = track_key(queued.artist, queued.title, queued.album)
        label = f"{queued.artist} - {queued.title}"
        entry = self.tracks.cache.find(next_key)
        if entry is None or (entry.cover is None and not entry.checked):
            info, (cover, checked) = await asyncio.gather(
                self._gather_info(
                    queued.title, queued.artist, queued.duration, queued.spotify_id
                ),
                self._queued_cover(queued),
            )
            if self._track_key != key:
                return
            self.tracks.put(next_key, Entry(info, cover, checked))
            _LOGGER.info("Prepared next track %s", label)
        self.next_ready = label
        self._next_key = next_key
        prepared = self.tracks.cache.find(next_key)
        if self.config.timeline_url is not None and prepared is not None:
            path = prepared.info.library_path
            if path:
                # Asking puts it first in the service's queue.
                await self._timeline(path)
        if self._decision is not None:
            self._publish(self._decision)

    async def prepare_playlists(
        self, names: list[str] | None, notify: bool = True
    ) -> None:
        """Look up every song in the library's Spotify playlists (or the
        named ones) through Music Assistant, so they play from the cache.
        Songs already cached are skipped. One run at a time."""
        if self._prepare_run is not None and not self._prepare_run.done():
            _LOGGER.info("Playlist preparation is already running")
            return
        self._prepare_run = self.hass.async_create_background_task(
            self._prepare_playlists(names, notify), "music_director prepare playlists"
        )

    async def _prepare_playlists(self, names: list[str] | None, notify: bool) -> None:
        mass = self._music_assistant()
        if mass is None:
            self._notify(
                notify, "Music Assistant is not set up: no playlists to prepare."
            )
            return
        wanted = {normalize(name) for name in names or ()}
        tracks: dict[str, QueuedTrack] = {}
        membership: dict[str, list[PlaylistSong]] = {}
        for playlist in await mass.music.get_library_playlists(limit=1000):
            if not any(
                m.provider_domain == "spotify" for m in playlist.provider_mappings
            ):
                continue
            if wanted and normalize(playlist.name) not in wanted:
                continue
            songs = membership.setdefault(playlist.name, [])
            try:
                playlist_tracks = await mass.music.get_playlist_tracks(
                    playlist.item_id, playlist.provider
                )
            except Exception as error:  # noqa: BLE001 - one playlist must not end the run
                _LOGGER.warning(
                    "Could not read playlist %s: %s",
                    playlist.name,
                    type(error).__name__,
                )
                continue
            for track in playlist_tracks:
                queued = _playlist_track(track)
                key = track_key(queued.artist, queued.title, queued.album)
                songs.append(PlaylistSong(key, queued.art_url))
                tracks.setdefault(key, queued)
        # The colour review panel lists songs by playlist.
        kept = await self.playlists.async_replace(membership, partial=bool(wanted))
        if kept:
            _LOGGER.warning(
                "%d playlists came back empty; kept their stored songs", len(kept)
            )
        chosen = list(membership)
        todo = []
        for key, queued in tracks.items():
            entry = self.tracks.cache.find(key)
            if entry is None or (entry.cover is None and not entry.checked):
                todo.append((key, queued))
        self._notify(
            notify,
            f"Preparing {len(todo)} of {len(tracks)} songs from "
            f"{len(chosen)} playlists ({len(tracks) - len(todo)} already cached).",
        )
        done = 0
        for start in range(0, len(todo), PREPARE_BATCH):
            batch = todo[start : start + PREPARE_BATCH]
            ids = [q.spotify_id for _, q in batch if q.spotify_id]
            recco = reccobeats_by_id(
                await self._get_json(
                    RECCOBEATS_URL, {"ids": ",".join(ids)}, "ReccoBeats"
                )
                if ids
                else None
            )
            for key, queued in batch:
                info, (cover, checked) = await asyncio.gather(
                    self._gather_info(
                        queued.title,
                        queued.artist,
                        queued.duration,
                        queued.spotify_id,
                        recco=recco.get(queued.spotify_id or "", {}),
                    ),
                    self._art_palette(queued.art_url),
                )
                self.tracks.put(key, Entry(info, cover, checked))
                done += 1
                await asyncio.sleep(PREPARE_PAUSE_SECONDS)
            _LOGGER.info("Prepared %d of %d playlist songs", done, len(todo))
            # Keep the progress if Home Assistant restarts mid-run.
            await self.tracks.async_save()
        self._notify(notify, f"Prepared {done} songs from {len(chosen)} playlists.")
        # Kept playlists' songs too, so a flaky night still queues them.
        stored = {
            song.key
            for name in chosen
            for song in self.playlists.playlists.get(name, ())
        }
        await self._queue_timelines(list(tracks.keys() | stored))
        if self.config.rich_playlists:
            rich, missing = flagged_songs(
                self.playlists.playlists, self.config.rich_playlists
            )
            if missing:
                _LOGGER.warning(
                    "rich_playlists names no stored playlist: %s", ", ".join(missing)
                )
            await self._queue_timelines(rich, rich=True)

    async def _queue_timelines(self, keys: list[str], rich: bool = False) -> None:
        """Hand the library songs among keys to the timeline service's
        nightly batch (it skips songs it has already analysed); rich asks
        for the rich tier."""
        if self.config.timeline_url is None:
            return
        paths = [
            entry.info.library_path
            for key in keys
            if (entry := self.tracks.cache.find(key)) is not None
            and entry.info.library_path
        ]
        if not paths:
            return
        try:
            async with self._session.post(
                f"{self.config.timeline_url}/queue",
                json={"paths": paths, "rich": rich},
                timeout=QUEUE_TIMEOUT,
            ) as response:
                body = await response.json(content_type=None)
            _LOGGER.info(
                "Queued %s of %d library songs for %s",
                (body or {}).get("queued"),
                len(paths),
                "rich events" if rich else "timelines",
            )
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            _LOGGER.warning("Timeline queue failed: %s", type(error).__name__)

    def playlist_names(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "songs": len(songs)}
            for name, songs in sorted(
                self.playlists.playlists.items(), key=lambda item: item[0].lower()
            )
        ]

    def playlist_colours(self, name: str) -> list[dict[str, Any]] | None:
        """What the lights would show for each song in a prepared playlist:
        the strip gradient, the area colours and where the colour comes from."""
        songs = self.playlists.playlists.get(name)
        if songs is None:
            return None
        rows = []
        for song in songs:
            artist, title, album = song.key.split("\n", 2)
            row: dict[str, Any] = {
                "key": song.key,
                "title": title,
                "artist": artist,
                "album": album,
                "art": song.art,
            }
            entry = self.tracks.cache.find(song.key)
            pin = self.pins.pins.find(title, artist, album)
            if entry is None and not (pin and (pin.color or pin.effect)):
                row["source"] = "pending"
                rows.append(row)
                continue
            if entry is not None:
                natural, family, level = _natural(entry)
                row["family"] = family
                row["intensity"] = round(level, 2)
                row["genres"] = list(entry.info.genres[:3])
                configured = find_override(self._effect_overrides, title, artist, album)
                row["auto_effect"] = (
                    configured.effect
                    if configured and configured.effect
                    else choose_effect(family, song.key, None)
                )
            else:
                natural = vibe_palette()
            pinned = named_palette(pin.color, "override") if pin and pin.color else None
            palette = pinned or natural
            row["source"] = (
                "pinned" if pinned else "cover" if natural.source == "cover" else "vibe"
            )
            row["pin"] = pin.color if pinned and pin else None
            row["effect_pin"] = pin.effect if pin and pin.effect in EFFECTS else None
            row["auto"] = to_hex(solid_colour(natural))
            row["colour"] = to_hex(solid_colour(palette))
            row["gradient"] = gradient(palette)
            row["areas"] = [
                to_hex(rgb) for rgb in area_colors(palette, len(self.config.areas))
            ]
            rows.append(row)
        return rows

    @callback
    def pin_song(
        self,
        title: str,
        artist: str,
        album: str,
        *,
        colour: str | None | Keep = KEEP,
        effect: str | None | Keep = KEEP,
    ) -> None:
        """Pin a colour and/or effect to a song's album (or the song, without
        an album); None unpins that one, KEEP leaves it."""
        self.pins.pins.update(title, artist, album, color=colour, effect=effect)
        self.pins.save()
        for director in self.zones:
            async_dispatcher_send(director.hass, director.signal)
            director._reapply()

    def _music_assistant(self) -> Any:
        for entry in self.hass.config_entries.async_entries("music_assistant"):
            data = getattr(entry, "runtime_data", None)
            if data is not None and getattr(data, "mass", None) is not None:
                return data.mass
        return None

    def _notify(self, notify: bool, message: str) -> None:
        _LOGGER.info(message)
        if not notify:
            return
        self.hass.async_create_task(
            self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "Music Director",
                    "message": message,
                    "notification_id": "music_director_prepare",
                },
            )
        )

    async def _queued_cover(self, queued: QueuedTrack) -> tuple[Palette | None, bool]:
        return await self._art_palette(queued.art_url)

    async def _art_palette(self, url: str | None) -> tuple[Palette | None, bool]:
        """The cover palette at url, and whether the art was decoded (so a
        None palette means the cover has no usable colour)."""
        if not url:
            return None, False
        data = await self._download(url)
        if data is None:
            return None, False
        try:
            return await self.hass.async_add_executor_job(_cover_palette, data), True
        except (OSError, ValueError) as error:
            _LOGGER.debug("Cover unreadable: %s", type(error).__name__)
            return None, False

    async def _spotify_queue(self) -> Any:
        """Spotify's queue for the account behind the Spotify player, with
        the Spotify integration's own sign-in. None when unavailable."""
        entity = er.async_get(self.hass).async_get(self.config.spotify)
        entry = (
            self.hass.config_entries.async_get_entry(entity.config_entry_id)
            if entity is not None and entity.config_entry_id
            else None
        )
        if entry is None:
            return None
        try:
            implementation = (
                await config_entry_oauth2_flow.async_get_config_entry_implementation(
                    self.hass, entry
                )
            )
            session = config_entry_oauth2_flow.OAuth2Session(
                self.hass, entry, implementation
            )
            await session.async_ensure_token_valid()
            token = session.token["access_token"]
        except Exception as error:  # noqa: BLE001 - lookahead is best effort
            _LOGGER.debug("Spotify sign-in unavailable: %s", type(error).__name__)
            return None
        try:
            async with self._session.get(
                SPOTIFY_QUEUE_URL,
                headers={"Authorization": f"Bearer {token}"},
                timeout=HTTP_TIMEOUT,
            ) as response:
                if response.status != 200:
                    _LOGGER.debug("Spotify queue returned HTTP %s", response.status)
                    return None
                return await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            _LOGGER.debug("Spotify queue failed: %s", type(error).__name__)
            return None

    def _idle_decision(self) -> Decision:
        idle = vibe_palette()
        return self._compose(
            "", "", "", TrackInfo(), idle, "default", "energy", idle.intensity
        )

    async def _decide(self, player: State, key: str) -> Decision:
        title = player.attributes.get("media_title") or ""
        artist = player.attributes.get("media_artist") or ""
        album = player.attributes.get("media_album_name") or ""
        entry = self.tracks.cache.find(key)
        if entry is None:
            info, cover = await asyncio.gather(
                self._player_info(player), self._cover_for(key)
            )
            entry = Entry(info, cover)
            self.tracks.put(key, entry)
        elif entry.cover is None and not entry.checked:
            # A missed cover is not remembered: try again on replay.
            entry = Entry(entry.info, await self._cover_for(key))
            self.tracks.put(key, entry)
        else:
            _LOGGER.debug("Cached: %s", key.replace("\n", " - "))
            if key not in self.tracks.cache.entries:
                # Found under another spelling: remember this one too.
                self.tracks.put(key, entry)
        info = entry.info
        palette, family, level = _natural(entry)
        # Colours come from pins (seeded from configured overrides); the
        # configured overrides still set effects.
        song = find_override(self._effect_overrides, title, artist, album)
        if song and song.effect:
            effect = song.effect
        else:
            effect = choose_effect(family, key, self._last_effect)
        decision = self._compose(
            title, artist, album, info, palette, family, effect, level
        )
        _LOGGER.info(
            "%s - %s: %s/%s%s, intensity %.2f, palette %s (hue %.0f), sources %s",
            artist,
            title,
            family,
            decision.effect,
            " (manual)" if decision.manual else "",
            level,
            decision.palette.source,
            decision.palette.hue,
            ",".join(info.sources) or "none",
        )
        return decision

    async def _get_json(self, url: str, params: dict[str, str], label: str) -> Any:
        try:
            async with self._session.get(
                url, params=params, timeout=HTTP_TIMEOUT, headers=API_HEADERS
            ) as response:
                if response.status != 200:
                    _LOGGER.debug("%s lookup returned HTTP %s", label, response.status)
                    return None
                return await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            # The exception text can carry request URLs with query values.
            _LOGGER.debug("%s lookup failed: %s", label, type(error).__name__)
            return None

    def _spotify_match(self, title: str, artist: str) -> str | None:
        state = self.hass.states.get(self.config.spotify)
        if state is None or state.state in ("unavailable", "unknown"):
            self.spotify_status = "unavailable"
            return None
        if same_track(
            title,
            artist,
            state.attributes.get("media_title") or "",
            state.attributes.get("media_artist") or "",
        ):
            self.spotify_status = "ok"
            return spotify_track_id(state.attributes.get("media_content_id"))
        self.spotify_status = "other track"
        return None

    async def _spotify_id(self, title: str, artist: str) -> str | None:
        """The track's Spotify ID from Spotify's media player. The speaker
        plays through Spotify Connect into Music Assistant and reports no
        ID, so this is the only source."""
        found = self._spotify_match(title, artist)
        if found or self.spotify_status == "unavailable":
            return found
        now = time.monotonic()
        if now - self._spotify_refreshed < SPOTIFY_REFRESH_GAP:
            return None
        self._spotify_refreshed = now
        try:
            await self.hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": self.config.spotify},
                blocking=True,
            )
        except Exception as error:  # noqa: BLE001 - polling is best effort
            _LOGGER.debug("Spotify refresh failed: %s", type(error).__name__)
        await asyncio.sleep(SPOTIFY_RETRY_SECONDS)
        return self._spotify_match(title, artist)

    async def _player_info(self, player: State) -> TrackInfo:
        title = player.attributes.get("media_title") or ""
        artist = player.attributes.get("media_artist") or ""
        return await self._gather_info(
            title,
            artist,
            player.attributes.get("media_duration"),
            await self._spotify_id(title, artist),
        )

    async def _gather_info(
        self,
        title: str,
        artist: str,
        duration: Any,
        spotify_id: str | None,
        recco: Any = None,
    ) -> TrackInfo:
        """Look the track up. recco is an already fetched ReccoBeats body,
        for batch runs."""
        info = TrackInfo()
        if recco is not None:
            apply_reccobeats(info, recco)
        elif spotify_id:
            apply_reccobeats(
                info,
                await self._get_json(RECCOBEATS_URL, {"ids": spotify_id}, "ReccoBeats"),
            )
        params = {"artist": artist, "title": title, "isrc": info.isrc or ""}
        if isinstance(duration, (int, float)) and duration > 0:
            params["duration"] = str(duration)
        apply_library(
            info,
            await self._get_json(
                f"{self.config.library_url}/lookup", params, "Library"
            ),
        )
        if not info.genres:
            apply_genres(
                info,
                await self._musicbrainz_genres(title, artist, info.isrc),
                "musicbrainz",
            )
        if not info.genres:
            apply_genres(
                info, await self._deezer_genres(title, artist, info.isrc), "deezer"
            )
        return info

    async def _musicbrainz(self, path: str, params: dict[str, str]) -> Any:
        """A MusicBrainz call, at most one a second across every zone."""
        lock = self.hass.data.setdefault(f"{DOMAIN}_musicbrainz_lock", asyncio.Lock())
        async with lock:
            wait = MUSICBRAINZ_SPACING - (
                time.monotonic() - self.hass.data.get(f"{DOMAIN}_musicbrainz_at", 0.0)
            )
            if wait > 0:
                await asyncio.sleep(wait)
            self.hass.data[f"{DOMAIN}_musicbrainz_at"] = time.monotonic()
            return await self._get_json(
                MUSICBRAINZ_URL + path, {**params, "fmt": "json"}, "MusicBrainz"
            )

    async def _musicbrainz_genres(
        self, title: str, artist: str, isrc: str | None
    ) -> tuple[str, ...]:
        """The credited artist's MusicBrainz genres: the recording by ISRC,
        else a sure search hit for title and artist."""
        if isrc:
            body = await self._musicbrainz(f"isrc/{isrc}", {"inc": "artist-credits"})
        else:
            first = re.split(r",|&| feat\.? | x ", artist, maxsplit=1)[0].strip()
            query = f'recording:"{title}" AND artist:"{first}"'
            body = await self._musicbrainz("recording/", {"query": query, "limit": "5"})
        mbid = musicbrainz_artist(body, title, artist)
        if mbid is None:
            return ()
        cache: dict[str, tuple[str, ...]] = self.hass.data.setdefault(
            f"{DOMAIN}_artist_genres", {}
        )
        if mbid not in cache:
            if len(cache) >= ARTIST_GENRES_KEPT:
                cache.pop(next(iter(cache)))
            cache[mbid] = musicbrainz_genres(
                await self._musicbrainz(f"artist/{mbid}", {"inc": "genres"})
            )
        return cache[mbid]

    async def _deezer_genres(
        self, title: str, artist: str, isrc: str | None
    ) -> tuple[str, ...]:
        """The Deezer album's genres, for the track by ISRC or a search."""
        if isrc:
            body = await self._get_json(f"{DEEZER_URL}track/isrc:{isrc}", {}, "Deezer")
        else:
            body = await self._get_json(
                f"{DEEZER_URL}search",
                {"q": f'artist:"{artist}" track:"{title}"', "limit": "1"},
                "Deezer",
            )
        album = deezer_album_id(body)
        if album is None:
            return ()
        return deezer_genres(
            await self._get_json(f"{DEEZER_URL}album/{album}", {}, "Deezer")
        )

    async def _cover_for(self, key: str) -> Palette | None:
        """The cover palette for the track in key. Spotify's art is used
        when Spotify reports the same track, since it changes with the
        title; otherwise the player's. Retries only while no art can be
        downloaded, and gives up if the track changes."""
        for attempt in range(COVER_ATTEMPTS):
            player, _ = self._player()
            if _track_key(player) != key:
                return None
            assert player is not None
            title = player.attributes.get("media_title") or ""
            artist = player.attributes.get("media_artist") or ""
            spotify = self.hass.states.get(self.config.spotify)
            sources = [player]
            if spotify is not None and same_track(
                title,
                artist,
                spotify.attributes.get("media_title") or "",
                spotify.attributes.get("media_artist") or "",
            ):
                sources.insert(0, spotify)
            for source in sources:
                data = await self._fetch_art(source)
                if data is None:
                    continue
                try:
                    cover = await self.hass.async_add_executor_job(_cover_palette, data)
                except (OSError, ValueError) as error:
                    _LOGGER.debug("Cover art unreadable: %s", type(error).__name__)
                    continue
                if cover is None:
                    _LOGGER.info(
                        "No usable cover colour for %s", key.replace("\n", " - ")
                    )
                return cover
            if attempt < COVER_ATTEMPTS - 1:
                await asyncio.sleep(COVER_RETRY_SECONDS)
        _LOGGER.info("No cover art for %s", key.replace("\n", " - "))
        return None

    async def _fetch_art(self, state: State) -> bytes | None:
        picture = state.attributes.get("entity_picture")
        if not picture:
            return None
        if not picture.startswith("http"):
            picture = f"http://127.0.0.1:{self.hass.http.server_port}{picture}"
        return await self._download(picture)

    async def _download(self, picture: str) -> bytes | None:
        try:
            async with self._session.get(picture, timeout=HTTP_TIMEOUT) as response:
                if response.status != 200:
                    return None
                # content.read(n) returns only what has arrived so far, which
                # truncated larger covers: read every chunk, up to the limit.
                data = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    data += chunk
                    if len(data) > MAX_ART_BYTES:
                        _LOGGER.debug("Cover art over %d bytes", MAX_ART_BYTES)
                        return None
                return bytes(data)
        except (aiohttp.ClientError, TimeoutError) as error:
            _LOGGER.debug("Cover art unavailable: %s", type(error).__name__)
            return None

    def _publish(self, decision: Decision) -> None:
        colours = area_colors(decision.palette, len(self.config.areas))
        info = decision.info
        self.hass.states.async_set(
            self.sensor,
            decision.effect,
            {
                "friendly_name": self.friendly_name,
                "icon": "mdi:palette",
                "title": decision.title,
                "artist": decision.artist,
                "genres": list(info.genres),
                "bpm": round(info.bpm) if info.bpm else None,
                "energy": info.energy,
                "valence": info.valence,
                "family": decision.family,
                "effect": decision.effect,
                "auto_effect": decision.primary.auto_effect,
                "effect_mode": decision.primary.mode,
                "strip_effects": {
                    virtual: look.effect for virtual, look in decision.outputs.items()
                },
                # For a player whose own LedFx shows the look (the laptop):
                # which player is followed, and each taking-part strip's
                # LedFx effect, ready to POST to /api/virtuals/<id>/effects.
                "player": self.followed,
                "external_ledfx": self.external_ledfx,
                "strip_looks": {
                    virtual: {"type": look.effect, "config": look.config}
                    for virtual, look in decision.outputs.items()
                    if virtual in self._active_strips() and not self._is_matrix(virtual)
                },
                # The matrix's look the same way, kept apart so a player's
                # LedFx with no matrix virtual can ignore it: the laptop's
                # LedFx renders it for the laptop streamer.
                "matrix_looks": {
                    virtual: {"type": look.effect, "config": look.config}
                    for virtual, look in decision.outputs.items()
                    if virtual in self._active_strips() and self._is_matrix(virtual)
                },
                "drop_flash_count": self.drop_flash_count,
                # A flash for that LedFx to play once each time seq rises:
                # each tool payload POSTs to /api/virtuals_tools/<id>.
                "flash": {"seq": self.flash_seq, "tools": self.flash_tools},
                "effect_config": {
                    k: v for k, v in decision.primary.config.items() if k != "gradient"
                },
                "palette_source": decision.palette.source,
                "palette_spread": spread_label(decision.palette),
                "colour_mode": "manual" if self.manual_rgb else "auto",
                "album": decision.album,
                "pinned_colour": self.current_pin(),
                "pinned_effect": self.current_pinned_effect(),
                "natural_palette_source": decision.natural.source,
                "spotify_status": self.spotify_status,
                "ledfx_status": self.ledfx_status,
                "section": self.section,
                "brightness_pct": self.brightness_pct,
                "area_brightness_pct": bulb_brightness_pct(
                    self.brightness_pct, self.section, self.vocals
                ),
                "section_label": self.section_label or None,
                "vocals": self.vocals,
                "auto_palette_source": decision.auto_palette.source,
                "intensity": round(decision.level, 3),
                "next_ready": self.next_ready,
                "metadata_sources": list(info.sources),
                "area_colors": {
                    area: list(colour)
                    for area, colour in zip(self.config.areas, colours, strict=True)
                },
                "ledfx_manual": self.ledfx_manual,
                # Dark through a drop's build-up bar in neon songs.
                "neon_sign": neon_sign(decision.palette) and not self._sign_hold,
                "timeline": self.timeline_status,
                "room_show": self.room_show_status,
                "sync_confidence": self.follower.confidence
                if self.follower is not None and self.follower.aligned
                else None,
                "gradient": gradient(decision.palette),
            },
        )

    @callback
    def set_room_shows(self, enabled: bool) -> None:
        """Music Room Shows: play authored shows on the strips when in sync."""
        self.room_shows = enabled
        async_dispatcher_send(self.hass, self.signal)

    async def _room(self, path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        """(HTTP status, body) from the room-show player; 0 when unreachable."""
        assert self.config.room_show_url is not None
        try:
            async with self._session.post(
                f"{self.config.room_show_url}/{path}",
                json=payload,
                timeout=ROOM_TIMEOUT,
            ) as response:
                return response.status, await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            _LOGGER.debug("Room show %s failed: %s", path, type(error).__name__)
            return 0, None

    async def _room_lookup(self, timeline: dict[str, Any]) -> str | None:
        """The player's id for this song's show, or None."""
        status, body = await self._room("show", {"timeline": timeline})
        if status == 200 and isinstance(body, dict) and isinstance(body.get("id"), str):
            return body["id"]
        return None

    async def _room_loop(self) -> None:
        while True:
            await asyncio.sleep(roomshow.HEARTBEAT_SECONDS)
            try:
                await self._room_step(time.monotonic(), time.time())
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOGGER.exception("Room show step failed")

    async def _room_step(self, now: float, wall: float) -> None:
        """Start, renew or release the room show for the current state."""
        player, _ = self._player()
        follower = self.follower
        strips = roomshow.covered(self._taking_part(), self.config.room_outputs)
        reason = roomshow.blocked(
            switched_on=self.room_shows,
            music_mode=self._is_on(self.config.enabled),
            playing=player is not None and player.state == "playing",
            show=self._show_id,
            aligned=follower is not None and follower.aligned,
            ledfx_manual=self.ledfx_manual,
            external_ledfx=self.external_ledfx,
            strips=strips,
        )
        if reason is None:
            assert follower is not None and follower.origin is not None
            if not self.room_show_active:
                await self._room_take(strips)
            status, body = await self._room(
                "play",
                {
                    "id": self._show_id,
                    "origin": roomshow.wall_origin(follower.origin, now, wall),
                    "brightness": self.brightness_pct / 100,
                    "outputs": [self.config.room_outputs[v] for v in strips],
                },
            )
            if status == 200:
                self._room_failures = 0
                self._set_room_status("playing")
                return
            error = body.get("error") if isinstance(body, dict) else None
            reason = "player: " + (str(error)[:80] if error else "unreachable")
            # LedFx can report streaming briefly after its effect is removed;
            # after a few refusals leave this song to LedFx.
            self._room_failures += 1
            if self._room_failures >= roomshow.MAX_REFUSALS:
                self._show_id = None
                self._room_refusal = reason
        elif reason == "no show" and self._room_refusal:
            reason = self._room_refusal
        if self.room_show_active:
            await self._room_release(reason)
        self._set_room_status(reason)

    async def _room_take(self, strips: list[str]) -> None:
        """Stop LedFx on the strips the show covers."""
        async with self._strip_lock:
            self.room_show_active = True
            for virtual in strips:
                self._sent.pop(virtual, None)
                await self._ledfx(virtual, "DELETE")

    async def _room_release(self, reason: str) -> None:
        """Stop the player and give the strips back to LedFx."""
        self.room_show_active = False
        await self._room("stop", {"reason": reason})
        self._reapply()

    def _set_room_status(self, status: str) -> None:
        if status == self.room_show_status:
            return
        self.room_show_status = status
        _LOGGER.debug("Room show: %s", status)
        if self._decision is not None and self._is_on(self.config.enabled):
            self._publish(self._decision)

    async def _ledfx(
        self,
        virtual: str,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        tool: bool = False,
    ) -> bool:
        """Call the strip's LedFx API. True when LedFx accepted it."""
        path = f"virtuals_tools/{virtual}" if tool else f"virtuals/{virtual}/effects"
        url = f"{self.config.ledfx_url}/api/{path}"
        try:
            async with self._session.request(
                method, url, json=payload, timeout=LEDFX_TIMEOUT
            ) as response:
                if response.status >= 400:
                    _LOGGER.warning(
                        "LedFx %s %s returned HTTP %s: %s",
                        virtual,
                        method,
                        response.status,
                        (await response.text())[:200],
                    )
                    self._set_output_status(virtual, "error")
                    return False
                self._set_output_status(virtual, "ok")
                return True
        except (aiohttp.ClientError, TimeoutError) as error:
            _LOGGER.warning("LedFx %s %s failed: %s", virtual, method, error)
            self._set_output_status(virtual, "unreachable")
            return False

    async def _ensure_transition(self, virtual: str) -> bool:
        """Set the strip's crossfade between effects. LedFx keeps virtual
        config on POST /api/virtuals with an id, so send the full config back
        with only transition_time changed. Returns True once it is in place."""
        if self.ledfx_manual:
            return False
        base = f"{self.config.ledfx_url}/api/virtuals"
        try:
            async with self._session.get(
                f"{base}/{virtual}", timeout=LEDFX_TIMEOUT
            ) as response:
                body = await response.json(content_type=None)
            config = dict(body[virtual]["config"])
            if config.get("transition_time") == self.config.transition_time:
                return True
            config["transition_time"] = self.config.transition_time
            async with self._session.post(
                base, json={"id": virtual, "config": config}, timeout=LEDFX_TIMEOUT
            ) as response:
                if response.status >= 400:
                    _LOGGER.warning(
                        "LedFx transition update returned %s", response.status
                    )
                    return False
            return True
        except (
            aiohttp.ClientError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
        ) as error:
            _LOGGER.warning("LedFx transition update failed: %s", type(error).__name__)
            return False

    async def _clear_strip(self, virtual: str) -> None:
        async with self._strip_lock:
            self._sent.pop(virtual, None)
            if not self.ledfx_manual:
                await self._ledfx(virtual, "DELETE")

    @callback
    def async_publish_initial(self) -> None:
        """Publish the sensor as off until the first decision, so automations
        and scripts that read it never reference a missing entity (Spook
        raises a repair for each one after a restart with Music Mode off)."""
        if self.hass.states.get(self.sensor) is None:
            self._publish_off()

    def _publish_off(self) -> None:
        self.hass.states.async_set(
            self.sensor,
            "off",
            {"friendly_name": self.friendly_name, "icon": "mdi:palette"},
        )

    async def _stop(self) -> None:
        self._track_key = None
        self._decision = None
        self._drop_timeline()
        self._publish_off()
        for virtual in self.config.strips.values():
            await self._clear_strip(virtual)
