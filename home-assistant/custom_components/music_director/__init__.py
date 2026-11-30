"""music_director: album-art colours and genre-aware LedFx effects per track."""

from __future__ import annotations

import os

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.typing import ConfigType

from .director import DOMAIN, Director, DirectorConfig, StripProfile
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

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required("player"): cv.entity_id,
                vol.Required("spotify"): cv.entity_id,
                vol.Required("enabled"): cv.entity_id,
                vol.Required("strips"): vol.All(
                    {cv.entity_id: cv.string}, vol.Length(min=1)
                ),
                vol.Required("ledfx_url"): cv.url,
                vol.Required("library_url"): cv.url,
                # song-timeline service; without it Music Mode stays reactive.
                vol.Optional("timeline_url"): cv.url,
                vol.Required("areas"): vol.All(cv.ensure_list, [cv.slug]),
                vol.Required("effect_select"): cv.entity_id,
                vol.Optional("profiles", default={}): {
                    cv.string: {
                        vol.Required("effect_select"): cv.entity_id,
                        vol.Optional("default_effect"): _effect_name,
                        vol.Optional("gain", default=1.0): vol.All(
                            vol.Coerce(float), vol.Range(min=0.1, max=1.0)
                        ),
                    },
                },
                vol.Optional("overrides", default=[]): vol.All(
                    cv.ensure_list, [OVERRIDE_SCHEMA]
                ),
                vol.Optional("transition_time", default=1.5): vol.All(
                    vol.Coerce(float), vol.Range(min=0, max=5)
                ),
                vol.Optional("audio_delay", default=0.0): vol.All(
                    vol.Coerce(float), vol.Range(min=0, max=10)
                ),
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    conf = config[DOMAIN]
    director = Director(
        hass,
        DirectorConfig(
            player=conf["player"],
            spotify=conf["spotify"],
            enabled=conf["enabled"],
            strips=conf["strips"],
            ledfx_url=conf["ledfx_url"].rstrip("/"),
            library_url=conf["library_url"].rstrip("/"),
            timeline_url=(conf.get("timeline_url") or "").rstrip("/") or None,
            areas=tuple(conf["areas"]),
            effect_select=conf["effect_select"],
            profiles={
                virtual: StripProfile(**profile)
                for virtual, profile in conf["profiles"].items()
            },
            overrides=tuple(SongOverride(**item) for item in conf["overrides"]),
            transition_time=conf["transition_time"],
            audio_delay=conf["audio_delay"],
            lastfm_key=os.environ.get("LASTFM_API_KEY") or None,
        ),
    )
    hass.data[DOMAIN] = director
    await director.pins.async_load(director.config.overrides)
    await director.tracks.async_load(await hass.async_add_executor_job(code_version))
    await director.playlists.async_load()
    # Music Colours sidebar panel (panel.py, panel.js).
    await async_setup_panel(hass)

    async def refresh(_call: ServiceCall) -> None:
        director.schedule(force=True)

    hass.services.async_register(DOMAIN, "refresh", refresh)

    async def preview_drop(_call: ServiceCall) -> None:
        if not await director.preview_drop():
            raise ServiceValidationError(
                "Enable Music Mode, Flash on drops, and at least one strip to test the flash."
            )

    hass.services.async_register(DOMAIN, "preview_drop", preview_drop)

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
        director.async_start()
    else:

        async def start(_event: Event) -> None:
            director.async_start()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, start)
    return True
