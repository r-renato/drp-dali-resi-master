"""DALI lamps as light entities."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ATTR_RGBW_COLOR,
    ATTR_RGBWW_COLOR,
    DOMAIN,
    ColorMode,
    LightEntity,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.group import IntegrationSpecificGroup
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import CONF_MAX_KELVIN, CONF_MIN_KELVIN
from .coordinator import (
    DaliConfigEntry,
    LampCoordinator,
    LampGroup,
    async_turn_off_lamps,
    async_turn_on_lamps,
)
from .entity import DaliEntity
from .power import PowerSupply
from .resi_gateway import DEVICE_TYPES, MAX_LEVEL

# The gateway client already serialises the requests.
PARALLEL_UPDATES = 0

COLOR_ATTRIBUTES = (ATTR_RGB_COLOR, ATTR_RGBW_COLOR, ATTR_RGBWW_COLOR)


def to_dali(value: int) -> int:
    """Convert 0-255 to 0-254, never switching off a value that is not zero."""
    return max(1, round(value * MAX_LEVEL / 255)) if value else 0


def from_dali(value: int) -> int:
    """Convert 0-254 to 0-255."""
    return min(255, round(value * 255 / MAX_LEVEL))


def suggest_entity_id(name: str) -> str:
    """Return the entity_id of a new light, without the name of the gateway."""
    return f"{DOMAIN}.{slugify(name)}"


def power_attributes(supply: PowerSupply | None) -> dict[str, Any]:
    """Return the state of the relay, if there is one."""
    if supply is None:
        return {}
    return {"power_supply": supply.state, "power_supply_entity": supply.entity_id}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a light for each lamp, zone and group."""
    data = entry.runtime_data
    async_add_entities(DaliLight(entry, lamp) for lamp in data.lamps)
    async_add_entities(DaliLightGroup(entry, group) for group in data.groups)


class DaliLightEntity(DaliEntity, LightEntity):
    """A light with its own full name."""

    @property
    def _cached_friendly_name(self) -> tuple[str | None, str | None]:
        """Keep the name of the gateway out of the name shown for the light.

        Home Assistant puts the name of the device before the name of all of its
        entities, but here the device is the gateway. This is not a public hook:
        without it the lights work the same, with a longer name.
        """
        name = self.name if isinstance(self.name, str) else None
        return name, (self.registry_entry and self.registry_entry.name) or name

    @_cached_friendly_name.setter
    def _cached_friendly_name(self, value: object) -> None:
        """Ignore the name computed by Home Assistant."""


class DaliLight(CoordinatorEntity[LampCoordinator], DaliLightEntity):
    """A DALI lamp."""

    def __init__(self, entry: DaliConfigEntry, coordinator: LampCoordinator) -> None:
        """Initialise the light."""
        CoordinatorEntity.__init__(self, coordinator)
        DaliLightEntity.__init__(self, entry)
        self._attr_name = coordinator.config[CONF_NAME]
        self.entity_id = suggest_entity_id(coordinator.config[CONF_NAME])
        self._attr_unique_id = coordinator.unique_id
        self._attr_color_mode = ColorMode(coordinator.color_mode)
        self._attr_supported_color_modes = {self._attr_color_mode}
        self._attr_min_color_temp_kelvin = coordinator.config[CONF_MIN_KELVIN]
        self._attr_max_color_temp_kelvin = coordinator.config[CONF_MAX_KELVIN]

    @property
    def available(self) -> bool:
        """Return if the lamp can be used."""
        return self.coordinator.available

    @property
    def is_on(self) -> bool | None:
        """Return if the lamp is on."""
        level = self.coordinator.level
        return None if level is None else level > 0

    @property
    def brightness(self) -> int | None:
        """Return the brightness."""
        level = self.coordinator.level
        return None if level is None else from_dali(level)

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return the colour temperature."""
        return self.coordinator.data.kelvin if self.coordinator.data else None

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the RGB colour."""
        return self._channels(3)  # type: ignore[return-value]

    @property
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Return the RGBW colour."""
        return self._channels(4)  # type: ignore[return-value]

    @property
    def rgbww_color(self) -> tuple[int, int, int, int, int] | None:
        """Return the RGBWW colour; the last two are DALI white and amber."""
        return self._channels(5)  # type: ignore[return-value]

    def _channels(self, count: int) -> tuple[int, ...] | None:
        channels = self.coordinator.data.channels if self.coordinator.data else None
        if channels is None or len(channels) != count:
            return None
        return tuple(from_dali(value) for value in channels)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the diagnostic data of the lamp, named as in version 1."""
        info = self.coordinator.info
        status = self.coordinator.data.status if self.coordinator.data else None

        def bit(index: int) -> bool | None:
            return None if status is None else bool(status >> index & 1)

        gear_failure = bit(0)
        device_type = DEVICE_TYPES.get(info.device_type or 0, "Unknown device")
        groups = self.coordinator.dali_groups
        return {
            **power_attributes(self.coordinator.supply),
            "lamp_address": self.coordinator.address,
            "lamp_device_type": (
                None
                if info.device_type is None
                else f"({info.device_type}) {device_type}"
            ),
            "lamp_device_fw_version": info.version,
            "lamp_errors": self.coordinator.error_count,
            "lamp_control_gear": None if gear_failure is None else not gear_failure,
            "lamp_failure": bit(1),
            "lamp_arc_power_on": bit(2),
            "lamp_query_limit_error": bit(3),
            "lamp_fade_running": bit(4),
            "lamp_reset_state": bit(5),
            "lamp_missing_short_address": bit(6),
            "lamp_power_failure": bit(7),
            "lamp_physical_min_level": info.physical_min_level,
            "lamp_dali_groups": (
                None
                if groups is None
                else [group for group in range(16) if groups >> group & 1]
            ),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the lamp on."""
        coordinator = self.coordinator
        await coordinator.async_power_on()
        level = to_dali(kwargs[ATTR_BRIGHTNESS]) if ATTR_BRIGHTNESS in kwargs else None
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            await coordinator.async_set_kelvin(
                int(kwargs[ATTR_COLOR_TEMP_KELVIN]), level
            )
            return
        for attribute in COLOR_ATTRIBUTES:
            if attribute in kwargs:
                channels = tuple(to_dali(value) for value in kwargs[attribute])
                await coordinator.async_set_channels(channels, level)
                return
        await coordinator.async_turn_on(level)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the lamp off."""
        await self.coordinator.async_turn_off()


class DaliLightGroup(DaliLightEntity):
    """The lamps of a zone, or some of them, as a single light."""

    _attr_icon = "mdi:lightbulb-group"

    def __init__(self, entry: DaliConfigEntry, group: LampGroup) -> None:
        """Initialise the light."""
        super().__init__(entry)
        self._lamps = group.lamps
        self._supply = group.supply
        self._commanding = 0
        self.group = IntegrationSpecificGroup(
            self, [lamp.unique_id for lamp in group.lamps]
        )
        self._attr_name = group.name
        self.entity_id = suggest_entity_id(group.name)
        self._attr_unique_id = group.unique_id
        self._attr_color_mode = (
            ColorMode.BRIGHTNESS
            if any(lamp.dimmable for lamp in group.lamps)
            else ColorMode.ONOFF
        )
        self._attr_supported_color_modes = {self._attr_color_mode}

    async def async_added_to_hass(self) -> None:
        """Follow the lamps."""
        for lamp in self._lamps:
            self.async_on_remove(lamp.async_add_listener(self._async_lamp_updated))

    @callback
    def _async_lamp_updated(self) -> None:
        # One change for each command, not one for each lamp.
        if not self._commanding:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return if at least one lamp can be used."""
        return any(lamp.available for lamp in self._lamps)

    @property
    def is_on(self) -> bool:
        """Return if at least one lamp is on."""
        return bool(self._lit_lamps)

    @property
    def brightness(self) -> int | None:
        """Return the average brightness of the dimmable lamps that are on."""
        if not (lit := self._lit_lamps):
            return None
        levels = [lamp.level or 0 for lamp in lit if lamp.dimmable]
        return from_dali(round(sum(levels) / len(levels))) if levels else 255

    @property
    def _lit_lamps(self) -> list[LampCoordinator]:
        return [lamp for lamp in self._lamps if lamp.available and lamp.level]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state of the relay."""
        return power_attributes(self._supply)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn all the lamps on."""
        level = to_dali(kwargs[ATTR_BRIGHTNESS]) if ATTR_BRIGHTNESS in kwargs else None
        if self._supply:
            await self._supply.async_turn_on(self._lamps)
        self._commanding += 1
        try:
            await async_turn_on_lamps(self._lamps, level)
        finally:
            self._commanding -= 1
            self._async_lamp_updated()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn all the lamps off; the relay stays on."""
        self._commanding += 1
        try:
            await async_turn_off_lamps(self._lamps)
        finally:
            self._commanding -= 1
            self._async_lamp_updated()
