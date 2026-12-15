"""music_director: album-art colours and genre-aware LedFx effects per track."""

from __future__ import annotations

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.typing import ConfigType

from . import roomshow
from .director import (
    DOMAIN,
    ZONES,
    Director,
    DirectorConfig,
    OtherPlayer,
    StripProfile,
)
from .metadata import SongOverride
from .palette import NAMED_HUES, hex_rgb
from .panel import async_setup_panel
from .rules import EFFECTS
from .trackcache import code_version


def _colour_name(value: object) -> str:
    """A NAMED_HUES colour name, or a #RRGGBB colour."""
    if hex_rgb(str(value)) is not None:
        return str(value).strip().lower()
    name = " ".join(str(value).lower().replace("_", " ").split())
    if name not in NAMED_HUES:
        raise vol.Invalid(
            f"unknown colour {value!r}; use #RRGGBB or one of {sorted(NAMED_HUES)}"
        )
    return name


def _effect_name(value: object) -> str:
    name = str(value).strip().lower().replace(" ", "_")
    if name not in EFFECTS:
        raise vol.Invalid(f"unknown effect {value!r}; use one of {list(EFFECTS)}")
    return name


OVERRIDE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional("artist"): cv.string,
            vol.Optional("album"): cv.string,
            vol.Optional("title"): cv.string,
            vol.Optional("color"): _colour_name,
            vol.Optional("effect"): _effect_name,
        }
    ),
    cv.has_at_least_one_key("artist", "album", "title"),
    cv.has_at_least_one_key("color", "effect"),
)

# What each zone sets for itself: its player, Music Mode toggle, LedFx
# instance, strips, areas and effect controls.
ZONE_FIELDS = {
    vol.Required("player"): cv.entity_id,
    vol.Required("enabled"): cv.entity_id,
    vol.Required("strips"): vol.All({cv.entity_id: cv.string}, vol.Length(min=1)),
    vol.Required("ledfx_url"): cv.url,
    vol.Required("areas"): vol.All(cv.ensure_list, [cv.slug]),
    vol.Required("effect_select"): cv.entity_id,
    vol.Optional("profiles", default={}): {
        cv.string: {
            vol.Required("effect_select"): cv.entity_id,
            vol.Optional("default_effect"): _effect_name,
            vol.Optional("gain", default=1.0): vol.All(
                vol.Coerce(float), vol.Range(min=0.1, max=1.0)
            ),
            vol.Optional("stems", default=[]): vol.All(
                cv.ensure_list,
                [vol.In(["drums", "bass", "vocals", "other"])],
                vol.Coerce(tuple),
            ),
            # An LED matrix virtual (StripProfile.matrix).
            vol.Optional("matrix", default=False): cv.boolean,
        },
    },
    vol.Optional("transition_time", default=1.5): vol.All(
        vol.Coerce(float), vol.Range(min=0, max=5)
    ),
    vol.Optional("audio_delay", default=0.0): vol.All(
        vol.Coerce(float), vol.Range(min=0, max=10)
    ),
    # More players to follow; the first one playing (the main player first)
    # wins. external_ledfx: that player's own LedFx shows the look (see
    # strip_looks in director.py).
    vol.Optional("other_players", default={}): {
        cv.entity_id: {
            vol.Optional("audio_delay", default=0.0): vol.All(
                vol.Coerce(float), vol.Range(min=0, max=10)
            ),
            vol.Optional("external_ledfx", default=False): cv.boolean,
        }
    },
}

CONFIG_SCHEMA = vol.Schema(
    {
        # The top level is the shared spaces' zone; zones adds the others,
        # which share its Spotify account, lookups and overrides.
        DOMAIN: vol.Schema(
            {
                **ZONE_FIELDS,
                vol.Required("spotify"): cv.entity_id,
                vol.Required("library_url"): cv.url,
                # song-timeline service; without it Music Mode stays reactive.
                vol.Optional("timeline_url"): cv.url,
                # Playlists (exact names) whose songs get the timeline
                # service's rich tier, for shows a director works on.
                vol.Optional("rich_playlists", default=[]): vol.All(
                    cv.ensure_list, [cv.string]
                ),
                # Music Studio room-show player for the shared strips
                # (roomshow.py): its URL and each LedFx virtual's output.
                vol.Optional("room_show"): {
                    vol.Required("url"): cv.url,
                    vol.Required("outputs"): {cv.string: vol.In(roomshow.OUTPUTS)},
                },
                vol.Optional("overrides", default=[]): vol.All(
                    cv.ensure_list, [OVERRIDE_SCHEMA]
                ),
                vol.Optional("zones", default={}): {cv.slug: vol.Schema(ZONE_FIELDS)},
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def _director_config(conf: ConfigType, zone: ConfigType, name: str) -> DirectorConfig:
    return DirectorConfig(
        player=zone["player"],
        spotify=conf["spotify"],
        enabled=zone["enabled"],
        strips=zone["strips"],
        ledfx_url=zone["ledfx_url"].rstrip("/"),
        library_url=conf["library_url"].rstrip("/"),
        timeline_url=(conf.get("timeline_url") or "").rstrip("/") or None,
        rich_playlists=tuple(conf.get("rich_playlists", ())),
        areas=tuple(zone["areas"]),
        effect_select=zone["effect_select"],
        profiles={
            virtual: StripProfile(**profile)
            for virtual, profile in zone["profiles"].items()
        },
        overrides=tuple(SongOverride(**item) for item in conf["overrides"]),
        transition_time=zone["transition_time"],
        audio_delay=zone["audio_delay"],
        other_players={
            entity: OtherPlayer(**profile)
            for entity, profile in zone["other_players"].items()
        },
        zone=name,
        # Only the shared spaces' strips are in the room the shows describe.
        **(
            {
                "room_show_url": conf["room_show"]["url"].rstrip("/"),
                "room_outputs": dict(conf["room_show"]["outputs"]),
            }
            if not name and "room_show" in conf
            else {}
        ),
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    conf = config[DOMAIN]
    director = Director(hass, _director_config(conf, conf, ""))
    zones = [director] + [
        Director(
            hass,
            _director_config(conf, zone, name),
            tracks=director.tracks,
            playlists=director.playlists,
            pins=director.pins,
        )
        for name, zone in conf["zones"].items()
    ]
    for each in zones:
        each.zones = zones
        each.async_publish_initial()
    hass.data[DOMAIN] = director
    hass.data[ZONES] = zones
    await director.pins.async_load(director.config.overrides)
    await director.tracks.async_load(await hass.async_add_executor_job(code_version))
    await director.playlists.async_load()
    # Music Colours sidebar panel (panel.py, panel.js).
    await async_setup_panel(hass)

    async def refresh(_call: ServiceCall) -> None:
        for each in zones:
            each.schedule(force=True)

    hass.services.async_register(DOMAIN, "refresh", refresh)

    by_zone = {each.config.zone: each for each in zones}

    async def preview_drop(call: ServiceCall) -> None:
        if not await by_zone[call.data["zone"]].preview_drop():
            raise ServiceValidationError(
                "To test the flash, turn on Music Mode, Flash on drops and at least "
                "one strip or the matrix, turn off LedFx Manual, and let a track "
                "start playing."
            )

    hass.services.async_register(
        DOMAIN,
        "preview_drop",
        preview_drop,
        schema=vol.Schema({vol.Optional("zone", default=""): vol.In(list(by_zone))}),
    )

    async def prepare_playlists(call: ServiceCall) -> None:
        await director.prepare_playlists(
            call.data.get("playlists"), call.data["notify"]
        )

    hass.services.async_register(
        DOMAIN,
        "prepare_playlists",
        prepare_playlists,
        schema=vol.Schema(
            {
                vol.Optional("playlists"): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional("notify", default=True): cv.boolean,
            }
        ),
    )
    # Music Mode Colour and Pin (lights), Brightness (number), Effect Pin
    # (select), Drop Flash and LedFx Manual (switches).
    for platform in (
        Platform.LIGHT,
        Platform.NUMBER,
        Platform.SELECT,
        Platform.SWITCH,
    ):
        hass.async_create_task(async_load_platform(hass, platform, DOMAIN, {}, config))

    if hass.is_running:
        for each in zones:
            each.async_start()
    else:

        async def start(_event: Event) -> None:
            for each in zones:
                each.async_start()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, start)
    return True
