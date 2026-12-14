"""Tests for how the music_director keeps the LedFx strip in step.

The director needs Home Assistant and aiohttp, which the offline test
environment lacks, so minimal stand-ins are installed just long enough to
import it. The LedFx calls are recorded instead of sent.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "home-assistant" / "custom_components" / "music_director"

ENABLED = "input_boolean.shared_music_mode"
STRIP = "input_boolean.music_mode_led_strip"
KITCHEN = "input_boolean.music_mode_kitchen_counter_strip"
WINDOW_EFFECT = "select.music_mode_effect"
COUNTER_EFFECT = "input_select.music_mode_kitchen_counter_effect"
MATRIX_EFFECT_SELECT = "input_select.bedroom_music_mode_matrix_effect"


class State:
    def __init__(
        self, entity_id: str, state: str, attributes: dict[str, Any] | None = None
    ) -> None:
        self.entity_id = entity_id
        self.state = state
        self.attributes = attributes or {}


def _stubs() -> dict[str, types.ModuleType]:
    def module(name: str, **attrs: Any) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        return mod

    class Store:
        def __init__(self, *args: Any) -> None:
            pass

        def async_delay_save(self, *args: Any) -> None:
            pass

    oauth = module("homeassistant.helpers.config_entry_oauth2_flow")
    registry = module("homeassistant.helpers.entity_registry")
    return {
        "aiohttp": module(
            "aiohttp",
            ClientTimeout=lambda **kwargs: kwargs,
            ClientError=type("ClientError", (Exception,), {}),
            WSMsgType=types.SimpleNamespace(TEXT=1),
        ),
        "homeassistant": module("homeassistant", __path__=[]),
        "homeassistant.const": module("homeassistant.const", STATE_ON="on"),
        "homeassistant.core": module(
            "homeassistant.core",
            Event=object,
            EventStateChangedData=dict,
            HomeAssistant=object,
            State=State,
            callback=lambda func: func,
        ),
        "homeassistant.helpers": module(
            "homeassistant.helpers",
            __path__=[],
            config_entry_oauth2_flow=oauth,
            entity_registry=registry,
        ),
        "homeassistant.helpers.config_entry_oauth2_flow": oauth,
        "homeassistant.helpers.entity_registry": registry,
        "homeassistant.helpers.aiohttp_client": module(
            "homeassistant.helpers.aiohttp_client",
            async_get_clientsession=lambda hass: None,
        ),
        "homeassistant.helpers.dispatcher": module(
            "homeassistant.helpers.dispatcher",
            async_dispatcher_send=lambda *args: None,
        ),
        "homeassistant.helpers.event": module(
            "homeassistant.helpers.event",
            async_track_state_change_event=lambda *args: None,
        ),
        "homeassistant.helpers.storage": module(
            "homeassistant.helpers.storage", Store=Store
        ),
        "homeassistant.util": module("homeassistant.util", __path__=[]),
        "homeassistant.util.json": module(
            "homeassistant.util.json", json_loads=json.loads
        ),
    }


def _load_director() -> types.ModuleType:
    if "music_director" not in sys.modules:
        package = types.ModuleType("music_director")
        package.__path__ = [str(PACKAGE_DIR)]
        sys.modules["music_director"] = package
    stubs = _stubs()
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        return importlib.import_module("music_director.director")
    finally:
        # Other test modules install their own Home Assistant stand-ins.
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


director = _load_director()
palette = importlib.import_module("music_director.palette")
metadata = importlib.import_module("music_director.metadata")
trackcache = importlib.import_module("music_director.trackcache")


class States:
    def __init__(self) -> None:
        self.values: dict[str, State] = {}

    def get(self, entity_id: str) -> State | None:
        return self.values.get(entity_id)

    def async_set(
        self, entity_id: str, state: str, attributes: dict[str, Any] | None = None
    ) -> None:
        self.values[entity_id] = State(entity_id, state, attributes)


class Hass:
    def __init__(self) -> None:
        self.states = States()
        self.tasks: list[asyncio.Task[Any]] = []

    def async_create_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task

    def async_create_background_task(self, coro: Any, name: str) -> asyncio.Task[Any]:
        return self.async_create_task(coro)

    async def settle(self) -> None:
        while pending := [t for t in self.tasks if not t.done()]:
            await asyncio.gather(*pending)


class LedFx:
    """Records strip calls. A call can be held open, and fails like LedFx
    while fail_with is set."""

    def __init__(self, owner: Any) -> None:
        self.owner = owner
        self.log: list[str] = []
        self.calls: list[tuple[str, Any]] = []
        self.targets: list[tuple[str, str]] = []
        self.tools: list[tuple[str, Any]] = []
        self.hold: asyncio.Event | None = None
        self.fail_with: str | None = None

    async def __call__(
        self, virtual: str, method: str, payload: Any = None, *, tool: bool = False
    ) -> bool:
        if tool:
            self.tools.append((virtual, payload))
            return self.fail_with is None
        self.calls.append((method, payload))
        self.targets.append((virtual, method))
        self.log.append(f"{method} start")
        if self.hold is not None:
            await self.hold.wait()
        self.log.append(f"{method} end")
        if self.fail_with is not None:
            self.owner._set_output_status(virtual, self.fail_with)
            return False
        self.owner._set_output_status(virtual, "ok")
        return True

    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]


def make_zone(hass: Hass, shared: Any) -> tuple[Any, LedFx]:
    """A bedroom zone beside the shared spaces' director, sharing its stores."""
    hass.states.async_set("input_boolean.bedroom_music_mode", "on")
    hass.states.async_set("input_boolean.bedroom_music_mode_led_strip", "on")
    config = director.DirectorConfig(
        player="media_player.bedroom_speaker",
        spotify="media_player.spotify",
        enabled="input_boolean.bedroom_music_mode",
        strips={"input_boolean.bedroom_music_mode_led_strip": "bedroom"},
        ledfx_url="http://bedroom-ledfx",
        library_url="http://library",
        areas=("desk_lamp", "floor_lamp"),
        effect_select="input_select.bedroom_music_mode_effect",
        transition_time=1.5,
        zone="bedroom",
    )
    bedroom = director.Director(  # type: ignore[arg-type]
        hass,
        config,
        tracks=shared.tracks,
        playlists=shared.playlists,
        pins=shared.pins,
    )
    shared.zones = bedroom.zones = [shared, bedroom]
    ledfx = LedFx(bedroom)
    bedroom._ledfx = ledfx
    return bedroom, ledfx


def make_director(
    *, kitchen: bool = False, profiles: bool = False
) -> tuple[Any, Hass, LedFx]:
    hass = Hass()
    hass.states.async_set(ENABLED, "on")
    hass.states.async_set(STRIP, "on")
    config = director.DirectorConfig(
        player="media_player.speaker",
        spotify="media_player.spotify",
        enabled=ENABLED,
        strips={STRIP: "strip", **({KITCHEN: "kitchen"} if kitchen else {})},
        ledfx_url="http://ledfx",
        library_url="http://library",
        areas=("kitchen", "lounge"),
        effect_select=WINDOW_EFFECT,
        profiles={
            "strip": director.StripProfile(WINDOW_EFFECT, "blade_power_plus"),
            "kitchen": director.StripProfile(COUNTER_EFFECT, "power", 0.55),
        }
        if profiles
        else {},
        transition_time=1.5,
    )
    music = director.Director(hass, config)  # type: ignore[arg-type]
    ledfx = LedFx(music)
    music._ledfx = ledfx
    return music, hass, ledfx


def song(music: Any, title: str = "Song") -> Any:
    return music._compose(
        title,
        "Artist",
        "Album",
        metadata.TrackInfo(),
        palette.vibe_palette(),
        "default",
        "energy",
        0.5,
    )


class TestStripUpdates(unittest.IsolatedAsyncioTestCase):
    async def test_new_track_starts_its_effect(self) -> None:
        music, _, ledfx = make_director()
        await music._apply(song(music))
        self.assertEqual(ledfx.methods(), ["POST"])

    async def test_unchanged_decision_leaves_ledfx_alone(self) -> None:
        music, _, ledfx = make_director()
        await music._apply(song(music))
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.methods(), ["POST"])

    async def test_brightness_change_updates_in_place(self) -> None:
        music, _, ledfx = make_director()
        await music._apply(song(music))
        music.brightness_pct = 40
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.methods(), ["POST", "PUT"])
        self.assertEqual(ledfx.calls[-1][1]["config"]["brightness"], 0.36)

    async def test_restarted_ledfx_gets_the_effect_again(self) -> None:
        # A PUT on an effect LedFx no longer runs is refused: start it.
        music, _, ledfx = make_director()
        await music._apply(song(music))
        music.brightness_pct = 40
        ledfx.fail_with = "error"
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.methods(), ["POST", "PUT", "POST"])

    async def test_unreachable_ledfx_is_not_hammered(self) -> None:
        music, _, ledfx = make_director()
        await music._apply(song(music))
        music.brightness_pct = 40
        ledfx.fail_with = "unreachable"
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.methods(), ["POST", "PUT"])

    async def test_ledfx_coming_back_restarts_the_effect(self) -> None:
        music, hass, ledfx = make_director()
        await music._apply(song(music))
        music._set_ledfx_status("unreachable")
        music._set_ledfx_status("ok")
        await hass.settle()
        self.assertEqual(ledfx.methods(), ["POST", "POST"])

    async def test_strip_off_lands_after_an_update_in_flight(self) -> None:
        music, hass, ledfx = make_director()
        ledfx.hold = asyncio.Event()
        update = hass.async_create_task(music._apply(song(music)))
        await asyncio.sleep(0)
        clear = hass.async_create_task(music._clear_strip("strip"))
        await asyncio.sleep(0)
        ledfx.hold.set()
        await asyncio.gather(update, clear)
        self.assertEqual(
            ledfx.log, ["POST start", "POST end", "DELETE start", "DELETE end"]
        )
        self.assertEqual(music._sent, {})

    async def test_strip_on_starts_the_current_effect(self) -> None:
        music, hass, ledfx = make_director()
        await music._apply(song(music))
        await music._clear_strip("strip")
        await music._strip_on(STRIP, "strip")
        self.assertEqual(ledfx.methods(), ["POST", "DELETE", "POST"])


class TestInitialSensor(unittest.TestCase):
    def test_each_zone_sensor_exists_as_off_before_the_first_decision(
        self,
    ) -> None:
        music, hass, _ = make_director()
        bedroom, _ = make_zone(hass, music)
        for each in (music, bedroom):
            each.async_publish_initial()
        self.assertEqual(
            {e: hass.states.get(e).state for e in (music.sensor, bedroom.sensor)},
            {"sensor.music_director": "off", "sensor.music_director_bedroom": "off"},
        )

    def test_a_published_decision_is_not_overwritten(self) -> None:
        music, hass, _ = make_director()
        hass.states.async_set(music.sensor, "energy", {"title": "Song"})
        music.async_publish_initial()
        self.assertEqual(hass.states.get(music.sensor).state, "energy")


class TestStripParticipation(unittest.IsolatedAsyncioTestCase):
    async def test_each_strip_starts_updates_and_stops_independently(self) -> None:
        music, hass, ledfx = make_director(kitchen=True)
        await music._apply(song(music))

        hass.states.async_set(KITCHEN, "on")
        music._on_change(
            types.SimpleNamespace(
                data={"entity_id": KITCHEN, "new_state": hass.states.get(KITCHEN)}
            )
        )
        await hass.settle()
        music.brightness_pct = 40
        await music._apply(music._recompose(music._decision))

        hass.states.async_set(STRIP, "off")
        music._on_change(
            types.SimpleNamespace(
                data={"entity_id": STRIP, "new_state": hass.states.get(STRIP)}
            )
        )
        await hass.settle()
        await music._apply(song(music, "Next"))

        self.assertEqual(
            ledfx.targets,
            [
                ("strip", "POST"),
                ("kitchen", "POST"),
                ("strip", "PUT"),
                ("kitchen", "PUT"),
                ("strip", "DELETE"),
                ("kitchen", "POST"),
            ],
        )
        self.assertEqual(set(music._sent), {"kitchen"})

    async def test_successful_output_does_not_hide_other_output_error(self) -> None:
        music, _, _ = make_director(kitchen=True)
        music._set_output_status("strip", "error")
        music._set_output_status("kitchen", "ok")
        self.assertEqual(music.ledfx_status, "error")
        music._set_output_status("strip", "ok")
        self.assertEqual(music.ledfx_status, "ok")


class TestAfterMusicModeEnds(unittest.IsolatedAsyncioTestCase):
    async def test_late_decision_changes_nothing(self) -> None:
        music, hass, ledfx = make_director()
        hass.states.async_set(ENABLED, "off")
        await music._apply(song(music))
        self.assertEqual(ledfx.calls, [])
        self.assertIsNone(hass.states.get(director.SENSOR))
        self.assertIsNone(music._decision)

    async def test_cover_found_after_the_track_changed_is_dropped(self) -> None:
        music, _, ledfx = make_director()
        await music._apply(song(music))
        music._track_key = "artist\nsong\nalbum"
        original = director.COVER_RECHECK_SECONDS
        director.COVER_RECHECK_SECONDS = (0.0,)

        async def cover_for(key: str) -> Any:
            music._track_key = "artist\nnext song\nalbum"
            return palette.vibe_palette()

        music._cover_for = cover_for
        try:
            await music._recheck_cover("artist\nsong\nalbum")
        finally:
            director.COVER_RECHECK_SECONDS = original
        self.assertEqual(ledfx.methods(), ["POST"])


class TestStripEffects(unittest.IsolatedAsyncioTestCase):
    async def test_auto_selects_geometry_and_an_override_only_updates_its_strip(
        self,
    ) -> None:
        music, hass, ledfx = make_director(kitchen=True, profiles=True)
        hass.states.async_set(KITCHEN, "on")
        await music._apply(song(music))

        windows, counter = (payload for _, payload in ledfx.calls)
        self.assertEqual(windows["type"], "blade_power_plus")
        self.assertEqual(windows["config"]["frequency_range"], "Beat")
        self.assertFalse(windows["config"]["mirror"])
        # The counter reacts to the music too, with its own effect.
        self.assertEqual(counter["type"], "power")
        self.assertIn("gradient", counter["config"])
        self.assertNotIn("gradient_roll", counter["config"])
        self.assertAlmostEqual(
            counter["config"]["brightness"],
            0.55 * windows["config"]["brightness"],
            places=3,
        )

        hass.states.async_set(COUNTER_EFFECT, "Melt")
        music._on_change(
            types.SimpleNamespace(
                data={
                    "entity_id": COUNTER_EFFECT,
                    "new_state": hass.states.get(COUNTER_EFFECT),
                }
            )
        )
        await hass.settle()
        self.assertEqual(
            ledfx.targets, [("strip", "POST"), ("kitchen", "POST"), ("kitchen", "POST")]
        )
        self.assertEqual(ledfx.calls[-1][1]["type"], "melt")

        hass.states.async_set(COUNTER_EFFECT, "Track Auto")
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.calls[-1][1]["type"], "energy")


class TestLedFxManual(unittest.IsolatedAsyncioTestCase):
    async def test_manual_leaves_ledfx_alone_and_off_resends_in_full(self) -> None:
        music, hass, ledfx = make_director()
        await music._apply(song(music))
        music.set_ledfx_manual(True)

        music.brightness_pct = 40
        await music._apply(music._recompose(music._decision))
        await music._clear_strip("strip")
        await music._strip_on(STRIP, "strip")
        self.assertFalse(music._flash())
        self.assertFalse(await music.preview_drop())
        self.assertEqual(ledfx.methods(), ["POST"])
        self.assertEqual(ledfx.tools, [])
        self.assertTrue(hass.states.get(director.SENSOR).attributes["ledfx_manual"])

        # The user may have changed anything: a full POST, not a diff.
        music.set_ledfx_manual(False)
        await hass.settle()
        self.assertEqual(ledfx.methods(), ["POST", "POST"])
        self.assertEqual(ledfx.calls[-1][1]["config"]["brightness"], 0.36)

    async def test_music_mode_off_in_manual_leaves_the_effect_running(self) -> None:
        music, hass, ledfx = make_director()
        await music._apply(song(music))
        music.set_ledfx_manual(True)
        await music._stop()
        self.assertEqual(ledfx.methods(), ["POST"])


class TestNeonSign(unittest.IsolatedAsyncioTestCase):
    async def test_sensor_says_whether_the_sign_suits_the_colour_shown(self) -> None:
        music, hass, _ = make_director()
        music.manual_rgb = (255, 0, 200)
        await music._apply(music._recompose(song(music)))
        self.assertTrue(hass.states.get(director.SENSOR).attributes["neon_sign"])

        music.manual_rgb = (255, 120, 0)
        await music._apply(music._recompose(music._decision))
        self.assertFalse(hass.states.get(director.SENSOR).attributes["neon_sign"])


choreo = importlib.import_module("music_director.choreo")
sync = importlib.import_module("music_director.sync")

TIMELINE = {
    "downbeats": [0.0, 30.0, 32.0, 48.0],
    "sections": [
        {"start": 0.0, "end": 32.0, "label": "verse"},
        {"start": 32.0, "end": 48.0, "label": "chorus"},
        {"start": 48.0, "end": 60.0, "label": "outro"},
    ],
    "drops": [{"time": 32.0, "build_start": 30.0, "strength": 0.9}],
    "envelope": {"fps": 50, "data": ""},
}


# The director keys tracks as artist, title and album.
TRACK = "Artist\nSong\nAlbum"


def with_timeline(music: Any) -> None:
    from dataclasses import replace

    music.config = replace(music.config, timeline_url="http://timeline")


class TestTimelineCues(unittest.IsolatedAsyncioTestCase):
    async def test_cues_set_sections_flash_the_drop_and_hold_the_sign(self) -> None:
        music, hass, ledfx = make_director()
        music.manual_rgb = (255, 0, 200)  # a neon colour: the sign takes part
        await music._apply(music._recompose(song(music)))
        follower = choreo.Follower(TIMELINE, neon_sign=True)
        music.follower = follower
        origin = 1000.0
        follower.checked_at(origin + 29.0, origin + 17.0, sync.Alignment(17.0, 0.8))

        def neon() -> bool:
            return hass.states.get(director.SENSOR).attributes["neon_sign"]

        # Joining mid-verse; the reactive trackers stand down.
        self.assertTrue(music._follow(origin + 29.0))
        self.assertEqual(music.section, "normal")
        # The build-up bar dims and darkens the sign.
        music._follow(origin + 30.5)
        self.assertEqual(music.section, "quiet")
        self.assertFalse(neon())
        # The drop: loud, the sign back on, the strips flash.
        music._follow(origin + 32.1)
        self.assertEqual(music.section, "loud")
        self.assertTrue(neon())
        await hass.settle()
        self.assertTrue(ledfx.tools)
        music._follow(origin + 49.0)
        self.assertEqual(music.section, "quiet")

    async def test_without_an_aligned_timeline_music_mode_stays_reactive(self) -> None:
        music, _, _ = make_director()
        self.assertFalse(music._follow(10.0))
        music.follower = choreo.Follower(TIMELINE, neon_sign=False)
        # Too little of the song heard yet: no alignment attempt, no cues.
        music._song_start = 100.0
        self.assertFalse(music._follow(105.0))
        self.assertIsNone(music._align_task)

    async def test_fetch_waits_for_analysis_then_follows(self) -> None:
        music, hass, _ = make_director()
        with_timeline(music)
        await music._apply(song(music))
        music._track_key = TRACK
        replies = [(202, {"status": "queued"}), (200, TIMELINE)]

        async def fake(path: str) -> tuple[int, Any]:
            self.assertEqual(path, "Artist/Album/01 Song.flac")
            return replies.pop(0)

        music._timeline = fake
        saved = director.TIMELINE_RETRY_SECONDS
        director.TIMELINE_RETRY_SECONDS = 0
        try:
            await music._fetch_timeline(TRACK, "Artist/Album/01 Song.flac")
        finally:
            director.TIMELINE_RETRY_SECONDS = saved
        self.assertIsNotNone(music.follower)
        self.assertEqual(
            hass.states.get(director.SENSOR).attributes["timeline"], "syncing"
        )

    async def test_songs_outside_the_library_keep_reacting(self) -> None:
        music, _, _ = make_director()
        with_timeline(music)
        decision = song(music)
        music._start_timeline(TRACK, decision)
        self.assertEqual(music.timeline_status, "not in library")

        async def missing(path: str) -> tuple[int, Any]:
            return 404, {"error": "not in the library"}

        music._timeline = missing
        music._track_key = TRACK
        await music._fetch_timeline(TRACK, "gone.flac")
        self.assertIsNone(music.follower)
        self.assertEqual(music.timeline_status, "not in library")

    async def test_a_new_track_drops_the_old_timeline(self) -> None:
        music, _, _ = make_director()
        with_timeline(music)
        music.follower = choreo.Follower(TIMELINE, neon_sign=True)
        music._sign_hold = True
        music._drop_timeline()
        self.assertIsNone(music.follower)
        self.assertFalse(music._sign_hold)
        self.assertEqual(music.timeline_status, "none")


class TestTimelineV2Cues(unittest.IsolatedAsyncioTestCase):
    def area_pct(self, hass: Any) -> int:
        return hass.states.get(director.SENSOR).attributes["area_brightness_pct"]

    async def test_a_break_goes_dark_and_the_hit_flashes_back(self) -> None:
        music, hass, ledfx = make_director()
        await music._apply(song(music))
        music._cue(choreo.Cue(16.0, choreo.SECTION, "blackout", "break"))
        await hass.settle()
        self.assertEqual(music.section, "blackout")
        self.assertLessEqual(self.area_pct(hass), 7)
        self.assertLess(ledfx.calls[-1][1]["config"]["brightness"], 0.1)
        music._cue(choreo.Cue(24.0, choreo.HIT, "loud", "chorus"))
        await hass.settle()
        self.assertEqual((music.section, music.section_label), ("loud", "chorus"))
        self.assertGreater(self.area_pct(hass), 70)
        self.assertTrue(ledfx.tools)

    async def test_chorus_labels_change_the_colours(self) -> None:
        music, hass, _ = make_director()
        await music._apply(song(music))
        before = hass.states.get(director.SENSOR).attributes["area_colors"]
        music._cue(choreo.Cue(30.0, choreo.SECTION, "loud", "chorus"))
        await hass.settle()
        after = hass.states.get(director.SENSOR).attributes["area_colors"]
        self.assertNotEqual(before, after)
        self.assertEqual(
            hass.states.get(director.SENSOR).attributes["section_label"], "chorus"
        )

    async def test_bulbs_follow_the_vocals(self) -> None:
        music, hass, _ = make_director()
        await music._apply(song(music))
        music._cue(choreo.Cue(0.0, choreo.VOCALS, on=True))
        singing = self.area_pct(hass)
        music._cue(choreo.Cue(20.0, choreo.VOCALS, on=False))
        self.assertLess(self.area_pct(hass), singing)
        self.assertIs(hass.states.get(director.SENSOR).attributes["vocals"], False)

    async def test_the_last_seconds_take_the_next_songs_colours(self) -> None:
        music, hass, _ = make_director()
        await music._apply(song(music))
        green = palette.Palette(hue=145.0, chroma=0.2, source="cover")
        music.tracks.put(
            "Next\nSong\nAlbum", trackcache.Entry(metadata.TrackInfo(), green)
        )
        music._next_key = "Next\nSong\nAlbum"
        music._cue(choreo.Cue(172.0, choreo.BLEND))
        await hass.settle()
        self.assertEqual(music._decision.auto_palette.hue, 145.0)
        # A chosen colour holds through the change of song.
        music._blend = None
        music.manual_rgb = (255, 0, 0)
        music._cue(choreo.Cue(172.0, choreo.BLEND))
        self.assertIsNone(music._blend)

    async def test_strips_swell_with_their_stems(self) -> None:
        music, hass, ledfx = make_director(kitchen=True, profiles=True)
        hass.states.async_set(KITCHEN, "on")
        music._strip_profiles["strip"] = director.StripProfile(
            WINDOW_EFFECT, "blade_power_plus", stems=("vocals",)
        )
        await music._apply(song(music))
        posts = len(ledfx.calls)
        follower = choreo.Follower(
            {
                "stems": {
                    "fps": 10,
                    "vocals": base64.b64encode(bytes([10] * 50 + [200] * 50)).decode(),
                }
            },
            neon_sign=False,
        )
        follower.origin = 0.0
        music._swell(follower, 4.0)  # quiet vocals: the strip dims
        await hass.settle()
        music._swell(follower, 9.5)  # loud vocals: back up
        await hass.settle()
        swells = ledfx.calls[posts:]
        self.assertEqual([method for method, _ in swells], ["PUT", "PUT"])
        self.assertEqual(set(swells[0][1]["config"]), {"brightness"})
        self.assertLess(
            swells[0][1]["config"]["brightness"], swells[1][1]["config"]["brightness"]
        )
        # The counter has no stems configured: it is left alone.
        self.assertEqual(ledfx.targets[posts:], [("strip", "PUT"), ("strip", "PUT")])


class TestDropFlash(unittest.IsolatedAsyncioTestCase):
    async def test_no_flash_on_an_effect_ledfx_does_not_run(self) -> None:
        music, hass, ledfx = make_director()
        ledfx.fail_with = "unreachable"
        await music._apply(song(music))
        self.assertFalse(music._flash())
        await hass.settle()
        self.assertEqual(ledfx.tools, [])

    async def test_drop_overlays_running_outputs_without_touching_their_effects(
        self,
    ) -> None:
        music, hass, ledfx = make_director(kitchen=True, profiles=True)
        hass.states.async_set(KITCHEN, "on")
        await music._apply(song(music))

        self.assertTrue(music._flash())
        self.assertFalse(music._flash())
        await hass.settle()

        self.assertEqual(ledfx.methods(), ["POST", "POST"])
        self.assertEqual([target for target, _ in ledfx.tools], ["strip", "kitchen"])
        windows, counter = [payload for _, payload in ledfx.tools]
        self.assertEqual(windows["tool"], "oneshot")
        self.assertEqual(windows["color"], counter["color"])
        self.assertGreater(windows["brightness"], counter["brightness"])
        self.assertGreater(counter["fade"], windows["fade"])
        self.assertEqual(music.drop_flash_count, 1)

    async def test_preview_uses_the_same_overlay_without_a_track(self) -> None:
        music, _, ledfx = make_director()
        await music._apply(song(music, title=""))
        self.assertFalse(music._flash())
        self.assertTrue(await music.preview_drop())
        self.assertEqual(len(ledfx.tools), 1)
        self.assertEqual(music.drop_flash_count, 0)
        music.set_drop_flash(False)
        self.assertFalse(await music.preview_drop())


class TestZones(unittest.IsolatedAsyncioTestCase):
    async def test_a_zone_publishes_its_own_sensor(self) -> None:
        shared, hass, shared_ledfx = make_director()
        bedroom, bedroom_ledfx = make_zone(hass, shared)
        await bedroom._apply(song(bedroom))
        sensor = hass.states.get("sensor.music_director_bedroom")
        self.assertEqual(sensor.attributes["friendly_name"], "Music Director Bedroom")
        self.assertEqual(
            list(sensor.attributes["area_colors"]), ["desk_lamp", "floor_lamp"]
        )
        # The shared spaces' sensor and LedFx are left alone.
        self.assertIsNone(hass.states.get(director.SENSOR))
        self.assertEqual(shared_ledfx.calls, [])
        self.assertEqual(bedroom_ledfx.targets, [("bedroom", "POST")])

    async def test_ending_a_zone_clears_only_that_zone(self) -> None:
        shared, hass, shared_ledfx = make_director()
        bedroom, bedroom_ledfx = make_zone(hass, shared)
        await shared._apply(song(shared))
        await bedroom._apply(song(bedroom))
        await bedroom._stop()
        self.assertEqual(hass.states.get("sensor.music_director_bedroom").state, "off")
        self.assertNotEqual(hass.states.get(director.SENSOR).state, "off")
        self.assertEqual(bedroom_ledfx.methods(), ["POST", "DELETE"])
        self.assertEqual(shared_ledfx.methods(), ["POST"])

    def test_a_zone_follows_whichever_of_its_players_is_playing(self) -> None:
        hass = Hass()
        config = director.DirectorConfig(
            player="media_player.bedroom_speaker",
            spotify="media_player.spotify",
            enabled="input_boolean.bedroom_music_mode",
            strips={},
            ledfx_url="http://bedroom-ledfx",
            library_url="http://library",
            areas=(),
            effect_select="input_select.bedroom_music_mode_effect",
            transition_time=1.5,
            audio_delay=1.0,
            other_players={"sensor.laptop_playback": director.OtherPlayer(0.0)},
            zone="bedroom",
        )
        music = director.Director(hass, config)  # type: ignore[arg-type]

        def playing(entity: str, title: str) -> None:
            hass.states.async_set(
                entity, "playing", {"media_title": title, "media_artist": "A"}
            )

        hass.states.async_set("media_player.bedroom_speaker", "idle")
        hass.states.async_set("sensor.laptop_playback", "idle")
        state, delay = music._player()
        self.assertEqual(state.entity_id, "media_player.bedroom_speaker")
        playing("sensor.laptop_playback", "From the laptop")
        state, delay = music._player()
        self.assertEqual(
            (state.attributes["media_title"], delay), ("From the laptop", 0.0)
        )
        # Both playing: the main player, first in order, wins.
        playing("media_player.bedroom_speaker", "From the speaker")
        state, delay = music._player()
        self.assertEqual(
            (state.attributes["media_title"], delay), ("From the speaker", 1.0)
        )

    async def test_the_laptops_own_ledfx_takes_the_look_and_this_one_goes_dark(
        self,
    ) -> None:
        hass = Hass()
        hass.states.async_set("input_boolean.bedroom_music_mode", "on")
        hass.states.async_set("input_boolean.bedroom_music_mode_led_strip", "on")
        config = director.DirectorConfig(
            player="media_player.bedroom_speaker",
            spotify="media_player.spotify",
            enabled="input_boolean.bedroom_music_mode",
            strips={"input_boolean.bedroom_music_mode_led_strip": "bedroom"},
            ledfx_url="http://bedroom-ledfx",
            library_url="http://library",
            areas=(),
            effect_select="input_select.bedroom_music_mode_effect",
            transition_time=1.5,
            other_players={
                "sensor.laptop_playback": director.OtherPlayer(external_ledfx=True)
            },
            zone="bedroom",
        )
        music = director.Director(hass, config)  # type: ignore[arg-type]
        ledfx = LedFx(music)
        music._ledfx = ledfx
        self.assertTrue(music._external(State("sensor.laptop_playback", "playing")))
        self.assertFalse(
            music._external(State("media_player.bedroom_speaker", "playing"))
        )

        # The speaker plays: this LedFx runs the strip.
        await music._apply(song(music))
        self.assertEqual(ledfx.methods(), ["POST"])
        # The laptop takes over: this LedFx stops, the sensor carries the look.
        music.external_ledfx = True
        music.followed = "sensor.laptop_playback"
        await music._apply(song(music, "From the laptop"))
        self.assertEqual(ledfx.methods(), ["POST", "DELETE"])
        sensor = hass.states.get("sensor.music_director_bedroom").attributes
        self.assertTrue(sensor["external_ledfx"])
        self.assertEqual(sensor["player"], "sensor.laptop_playback")
        look = sensor["strip_looks"]["bedroom"]
        self.assertEqual(look["type"], sensor["strip_effects"]["bedroom"])
        self.assertIn("brightness", look["config"])
        # Nothing more reaches this LedFx while the laptop plays.
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.methods(), ["POST", "DELETE"])
        # The speaker again: this LedFx starts the effect afresh.
        music.external_ledfx = False
        music.followed = "media_player.bedroom_speaker"
        await music._apply(song(music, "Back on the speaker"))
        self.assertEqual(ledfx.methods(), ["POST", "DELETE", "POST"])

    def matrix_zone(self) -> tuple[Any, Hass, LedFx]:
        hass = Hass()
        for toggle in (
            "input_boolean.bedroom_music_mode",
            "input_boolean.bedroom_music_mode_led_strip",
            "input_boolean.bedroom_music_mode_matrix",
        ):
            hass.states.async_set(toggle, "on")
        config = director.DirectorConfig(
            player="media_player.bedroom_speaker",
            spotify="media_player.spotify",
            enabled="input_boolean.bedroom_music_mode",
            strips={
                "input_boolean.bedroom_music_mode_led_strip": "bedroom",
                "input_boolean.bedroom_music_mode_matrix": "matrix",
            },
            ledfx_url="http://bedroom-ledfx",
            library_url="http://library",
            areas=(),
            effect_select="input_select.bedroom_music_mode_effect",
            profiles={
                "matrix": director.StripProfile(
                    MATRIX_EFFECT_SELECT, default_effect="power", matrix=True
                )
            },
            transition_time=1.5,
            other_players={
                "sensor.laptop_playback": director.OtherPlayer(external_ledfx=True)
            },
            zone="bedroom",
        )
        music = director.Director(hass, config)  # type: ignore[arg-type]
        ledfx = LedFx(music)
        music._ledfx = ledfx
        return music, hass, ledfx

    async def test_the_matrix_plays_the_2d_counterpart_in_the_track_colours(
        self,
    ) -> None:
        music, hass, ledfx = self.matrix_zone()
        await music._apply(song(music))
        looks = dict(
            zip((target for target, _ in ledfx.targets), (p for _, p in ledfx.calls))
        )
        # The strip's default "power" maps to the matrix's equalizer.
        self.assertEqual(looks["bedroom"]["type"], "energy")
        self.assertEqual(looks["matrix"]["type"], "equalizer2d")
        self.assertIn("gradient", looks["matrix"]["config"])
        self.assertEqual(looks["matrix"]["config"]["bands"], 64)

        # Track Auto follows the strip's genre pick instead.
        hass.states.async_set(MATRIX_EFFECT_SELECT, "Track Auto")
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.targets[-1], ("matrix", "POST"))
        self.assertEqual(ledfx.calls[-1][1]["type"], "bands_matrix")

        # A picked 2D effect wins; a strip effect name is not offered.
        hass.states.async_set(MATRIX_EFFECT_SELECT, "Bands Matrix")
        self.assertEqual(
            music._recompose(music._decision).outputs["matrix"].mode, "manual"
        )
        hass.states.async_set(MATRIX_EFFECT_SELECT, "Plasma2d")
        await music._apply(music._recompose(music._decision))
        self.assertEqual(ledfx.calls[-1][1]["type"], "plasma2d")
        hass.states.async_set(MATRIX_EFFECT_SELECT, "Melt")
        decision = music._recompose(music._decision)
        self.assertEqual(decision.outputs["matrix"].effect, "equalizer2d")
        self.assertEqual(decision.outputs["matrix"].mode, "auto")

    async def test_spotify_vinyl_pauses_only_the_matrix_and_resumes_it(
        self,
    ) -> None:
        music, hass, ledfx = self.matrix_zone()
        await music._apply(song(music))
        self.assertEqual(ledfx.targets, [("bedroom", "POST"), ("matrix", "POST")])

        def select(option: str) -> None:
            hass.states.async_set(MATRIX_EFFECT_SELECT, option)
            music._on_change(
                types.SimpleNamespace(
                    data={
                        "entity_id": MATRIX_EFFECT_SELECT,
                        "new_state": hass.states.get(MATRIX_EFFECT_SELECT),
                    }
                )
            )

        select("Spotify Vinyl")
        await hass.settle()
        # The matrix's effect stops; the strip keeps running untouched.
        self.assertEqual(ledfx.targets[2:], [("matrix", "DELETE")])
        await music._apply(song(music, "Next"))
        self.assertEqual(ledfx.targets[3:], [("bedroom", "POST")])
        sensor = hass.states.get("sensor.music_director_bedroom").attributes
        self.assertNotIn("matrix", sensor["strip_looks"])
        self.assertEqual(sensor["matrix_looks"], {})

        select("Auto")
        await hass.settle()
        self.assertEqual(ledfx.targets[-1], ("matrix", "POST"))
        self.assertEqual(ledfx.calls[-1][1]["type"], "equalizer2d")

    async def test_the_laptops_ledfx_takes_the_strip_and_the_matrix(
        self,
    ) -> None:
        music, hass, ledfx = self.matrix_zone()
        await music._apply(song(music))
        music.external_ledfx = True
        music.followed = "sensor.laptop_playback"
        await music._apply(song(music, "From the laptop"))
        # This LedFx lets go of both outputs.
        self.assertEqual(
            ledfx.targets[2:], [("bedroom", "DELETE"), ("matrix", "DELETE")]
        )
        hass.states.async_set("input_boolean.bedroom_music_mode_matrix", "off")
        hass.states.async_set("input_boolean.bedroom_music_mode_matrix", "on")
        await music._strip_on("input_boolean.bedroom_music_mode_matrix", "matrix")
        self.assertEqual(len(ledfx.targets), 4)
        sensor = hass.states.get("sensor.music_director_bedroom").attributes
        self.assertEqual(list(sensor["strip_looks"]), ["bedroom"])
        # The laptop's LedFx gets the matrix's look apart from the strips'.
        look = sensor["matrix_looks"]["matrix"]
        self.assertEqual(look["type"], sensor["strip_effects"]["matrix"])
        self.assertIn("gradient", look["config"])

    async def test_a_flash_in_laptop_mode_is_published_for_the_laptops_ledfx(
        self,
    ) -> None:
        music, hass, ledfx = self.matrix_zone()
        music.external_ledfx = True
        music.followed = "sensor.laptop_playback"
        await music._apply(song(music, "From the laptop"))
        calls = len(ledfx.targets)

        self.assertTrue(await music.preview_drop())
        # Nothing reaches this LedFx; the sensor carries one flash per output.
        self.assertEqual(len(ledfx.targets), calls)
        self.assertEqual(ledfx.tools, [])
        flash = hass.states.get("sensor.music_director_bedroom").attributes["flash"]
        self.assertEqual(flash["seq"], 1)
        self.assertEqual(set(flash["tools"]), {"bedroom", "matrix"})
        self.assertEqual(flash["tools"]["matrix"]["tool"], "oneshot")
        # A preview is not a drop.
        self.assertEqual(music.drop_flash_count, 0)

        self.assertTrue(await music.preview_drop())
        flash = hass.states.get("sensor.music_director_bedroom").attributes["flash"]
        self.assertEqual(flash["seq"], 2)

    def test_zone_controls_are_named_by_zone(self) -> None:
        shared, hass, _ = make_director()
        bedroom, _ = make_zone(hass, shared)
        self.assertEqual(shared.entity_name("Music Mode Colour"), "Music Mode Colour")
        self.assertEqual(
            shared.unique_id("music_director_colour"), "music_director_colour"
        )
        self.assertEqual(
            bedroom.entity_name("Music Mode Colour"), "Bedroom Music Mode Colour"
        )
        self.assertEqual(
            bedroom.unique_id("music_director_colour"), "music_director_colour_bedroom"
        )
        self.assertNotEqual(shared.signal, bedroom.signal)

    async def test_a_pin_set_in_one_zone_recolours_every_zone(self) -> None:
        shared, hass, shared_ledfx = make_director()
        bedroom, bedroom_ledfx = make_zone(hass, shared)
        await shared._apply(song(shared))
        await bedroom._apply(song(bedroom))
        bedroom.pin_song("Song", "Artist", "Album", colour="deep blue")
        await hass.settle()
        self.assertIs(shared.pins, bedroom.pins)
        for music in (shared, bedroom):
            self.assertEqual(music._decision.palette.source, "override")
        self.assertEqual(shared_ledfx.methods(), ["POST", "PUT"])
        self.assertEqual(bedroom_ledfx.methods(), ["POST", "PUT"])


def make_room() -> tuple[Any, Hass, LedFx, list[tuple[str, Any]]]:
    """A shared director with a room-show player covering the window strip
    (not the kitchen), playing a song whose timeline is in sync."""
    hass = Hass()
    for entity in (ENABLED, STRIP, KITCHEN):
        hass.states.async_set(entity, "on")
    hass.states.async_set("media_player.speaker", "playing")
    config = director.DirectorConfig(
        player="media_player.speaker",
        spotify="media_player.spotify",
        enabled=ENABLED,
        strips={STRIP: "strip", KITCHEN: "kitchen"},
        ledfx_url="http://ledfx",
        library_url="http://library",
        areas=("kitchen",),
        effect_select=WINDOW_EFFECT,
        transition_time=1.5,
        room_show_url="http://room-show:8081",
        room_outputs={"strip": "windows"},
    )
    music = director.Director(hass, config)  # type: ignore[arg-type]
    ledfx = LedFx(music)
    music._ledfx = ledfx
    calls: list[tuple[str, Any]] = []
    music.room_reply = (200, {"state": "playing"})

    async def room(path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        calls.append((path, payload))
        return music.room_reply if path == "play" else (200, {})

    music._room = room
    music.room_shows = True
    music._show_id = "show"
    music.follower = types.SimpleNamespace(aligned=True, origin=950.0, confidence=0.9)
    return music, hass, ledfx, calls


class TestRoomShows(unittest.IsolatedAsyncioTestCase):
    async def test_a_synced_show_takes_only_the_covered_strip_from_ledfx(self) -> None:
        music, hass, ledfx, calls = make_room()
        await music._apply(song(music))
        ledfx.calls.clear()
        ledfx.targets.clear()
        await music._room_step(1000.0, 1_700_000_000.0)
        self.assertEqual(ledfx.targets, [("strip", "DELETE")])
        path, payload = calls[-1]
        self.assertEqual(path, "play")
        self.assertEqual(payload["id"], "show")
        self.assertEqual(payload["origin"], 1_700_000_000.0 - 50.0)
        self.assertEqual(payload["outputs"], ["windows"])
        self.assertEqual(music.room_show_status, "playing")
        # While the show runs LedFx keeps the kitchen and leaves the windows.
        ledfx.targets.clear()
        music.brightness_pct = 40
        await music._apply(music._recompose(music._decision))
        self.assertEqual([t for t, _ in ledfx.targets], ["kitchen"])
        await music._strip_on(STRIP, "strip")
        self.assertEqual([t for t, _ in ledfx.targets], ["kitchen"])
        # Renewals do not touch LedFx again.
        await music._room_step(1001.0, 1_700_000_001.0)
        self.assertEqual([t for t, _ in ledfx.targets], ["kitchen"])
        self.assertEqual(calls[-1][1]["origin"], 1_700_000_001.0 - 51.0)

    async def test_pausing_stops_the_player_and_gives_the_strip_back(self) -> None:
        music, hass, ledfx, calls = make_room()
        await music._apply(song(music))
        await music._room_step(1000.0, 1_700_000_000.0)
        ledfx.targets.clear()
        hass.states.async_set("media_player.speaker", "paused")
        await music._room_step(1001.0, 1_700_000_001.0)
        await hass.settle()
        self.assertEqual(calls[-1], ("stop", {"reason": "not playing"}))
        self.assertFalse(music.room_show_active)
        self.assertIn(("strip", "POST"), ledfx.targets)
        self.assertEqual(music.room_show_status, "not playing")

    async def test_a_new_track_releases_the_show(self) -> None:
        music, hass, ledfx, calls = make_room()
        await music._apply(song(music))
        await music._room_step(1000.0, 1_700_000_000.0)
        music._drop_timeline()
        await music._room_step(1001.0, 1_700_000_001.0)
        self.assertEqual(calls[-1], ("stop", {"reason": "no show"}))

    async def test_repeated_refusals_leave_the_song_to_ledfx(self) -> None:
        music, hass, ledfx, calls = make_room()
        await music._apply(song(music))
        music.room_reply = (409, {"error": "LedFx is streaming to the room"})
        for second in range(director.roomshow.MAX_REFUSALS + 1):
            await music._room_step(1000.0 + second, 1_700_000_000.0 + second)
        await hass.settle()
        plays = [c for c in calls if c[0] == "play"]
        self.assertEqual(len(plays), director.roomshow.MAX_REFUSALS)
        self.assertIsNone(music._show_id)
        self.assertEqual(
            music.room_show_status, "player: LedFx is streaming to the room"
        )
        self.assertFalse(music.room_show_active)
        self.assertEqual(ledfx.targets[-1], ("strip", "POST"))

    async def test_nothing_is_sent_while_switched_off(self) -> None:
        music, hass, ledfx, calls = make_room()
        music.room_shows = False
        await music._apply(song(music))
        ledfx.targets.clear()
        await music._room_step(1000.0, 1_700_000_000.0)
        self.assertEqual(calls, [])
        self.assertEqual(ledfx.targets, [])
        self.assertEqual(music.room_show_status, "off")


if __name__ == "__main__":
    unittest.main()
