"""Music Mode Drop Flash (flash the strip when a song drops), LedFx
Manual (leave LedFx to the user) and Music Room Shows (play authored shows)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .director import ZONES, Director


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    if discovery_info is None:
        return
    async_add_entities(
        entity
        for director in hass.data[ZONES]
        for entity in (
            DropFlash(director),
            LedFxManual(director),
            *([RoomShows(director)] if director.config.room_show_url else []),
        )
    )


class DropFlash(SwitchEntity, RestoreEntity):
    _attr_icon = "mdi:flash"
    _attr_should_poll = False

    def __init__(self, director: Director) -> None:
        self._director = director
        self._attr_name = director.entity_name("Music Mode Drop Flash")
        self._attr_unique_id = director.unique_id("music_director_drop_flash")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        # On by default; a switched-off flash stays off across restarts.
        if last is not None and last.state == STATE_OFF:
            self._director.set_drop_flash(False)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._director.signal, self.async_write_ha_state
            )
        )

    @property
    def is_on(self) -> bool:
        return self._director.drop_flash

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._director.set_drop_flash(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._director.set_drop_flash(False)


class LedFxManual(SwitchEntity, RestoreEntity):
    """While on, Music Mode sends nothing to LedFx; the bulbs still follow
    the music. Off resends the current track's look."""

    _attr_icon = "mdi:tune-vertical"
    _attr_should_poll = False

    def __init__(self, director: Director) -> None:
        self._director = director
        self._attr_name = director.entity_name("Music Mode LedFx Manual")
        self._attr_unique_id = director.unique_id("music_director_ledfx_manual")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        # Off by default; manual control holds across restarts.
        if last is not None and last.state == STATE_ON:
            self._director.set_ledfx_manual(True)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._director.signal, self.async_write_ha_state
            )
        )

    @property
    def is_on(self) -> bool:
        return self._director.ledfx_manual

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._director.set_ledfx_manual(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._director.set_ledfx_manual(False)


class RoomShows(SwitchEntity, RestoreEntity):
    """While on, a song with an authored Music Studio show plays it on the
    shared strips once its timeline is in sync; LedFx stands aside on those
    strips until the song, sync or playback changes."""

    _attr_icon = "mdi:movie-open-play"
    _attr_should_poll = False

    def __init__(self, director: Director) -> None:
        self._director = director
        self._attr_name = director.entity_name("Music Room Shows")
        self._attr_unique_id = director.unique_id("music_director_room_shows")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        # Off by default until the room is commissioned.
        if last is not None and last.state == STATE_ON:
            self._director.set_room_shows(True)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._director.signal, self.async_write_ha_state
            )
        )

    @property
    def is_on(self) -> bool:
        return self._director.room_shows

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._director.set_room_shows(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._director.set_room_shows(False)
