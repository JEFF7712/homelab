"""Music Mode Effect Pin: an effect pinned to the playing album, or Auto."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .director import ZONES, Director
from .rules import EFFECTS

AUTO = "Auto"


def effect_label(effect: str) -> str:
    return effect.replace("_", " ").title()


EFFECT_BY_LABEL = {effect_label(effect): effect for effect in EFFECTS}


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    if discovery_info is None:
        return
    async_add_entities(EffectPin(director) for director in hass.data[ZONES])


class EffectPin(SelectEntity):
    """The effect pinned to the playing track's album; Auto unpins it."""

    _attr_icon = "mdi:pin"
    _attr_should_poll = False

    def __init__(self, director: Director) -> None:
        self._attr_options = [AUTO, *EFFECT_BY_LABEL]
        self._director = director
        self._attr_name = director.entity_name("Music Mode Effect Pin")
        self._attr_unique_id = director.unique_id("music_director_effect_pin")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._director.signal, self.async_write_ha_state
            )
        )

    @property
    def available(self) -> bool:
        return self._director.current_track is not None

    @property
    def current_option(self) -> str:
        effect = self._director.current_pinned_effect()
        return effect_label(effect) if effect else AUTO

    async def async_select_option(self, option: str) -> None:
        self._director.set_effect_pin(EFFECT_BY_LABEL.get(option))
