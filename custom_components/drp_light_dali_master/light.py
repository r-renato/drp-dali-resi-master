"""DALI lamps as light entities."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ATTR_RGBW_COLOR,
    ATTR_RGBWW_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_COLOR_MODE,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
    DOMAIN,
)
from .coordinator import DaliConfigEntry, LampCoordinator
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


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one light for each lamp of the gateway."""
    for subentry_id, coordinator in entry.runtime_data.lamps.items():
        async_add_entities(
            [DaliLight(coordinator, entry, entry.subentries[subentry_id])],
            config_subentry_id=subentry_id,
        )


class DaliLight(CoordinatorEntity[LampCoordinator], LightEntity):
    """A DALI lamp."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self,
        coordinator: LampCoordinator,
        entry: DaliConfigEntry,
        subentry: ConfigSubentry,
    ) -> None:
        """Initialise the light."""
        super().__init__(coordinator)
        self._attr_unique_id = subentry.unique_id
        self._attr_color_mode = ColorMode(subentry.data[CONF_COLOR_MODE])
        self._attr_supported_color_modes = {self._attr_color_mode}
        self._attr_min_color_temp_kelvin = subentry.data.get(
            CONF_MIN_KELVIN, DEFAULT_MIN_KELVIN
        )
        self._attr_max_color_temp_kelvin = subentry.data.get(
            CONF_MAX_KELVIN, DEFAULT_MAX_KELVIN
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(subentry.unique_id))},
            name=subentry.title,
            model="DALI lamp",
        )
        # "via_device" is deprecated since Home Assistant 2026.8.
        if "via_device_id" in DeviceInfo.__annotations__:
            self._attr_device_info["via_device_id"] = entry.runtime_data.device_id
        else:
            self._attr_device_info["via_device"] = (DOMAIN, entry.entry_id)

    @property
    def available(self) -> bool:
        """Return if the lamp is powered and has been read."""
        return (
            super().available
            and self.coordinator.powered
            and self.coordinator.data is not None
        )

    @property
    def is_on(self) -> bool | None:
        """Return if the lamp is on."""
        level = self._level
        return None if level is None else level > 0

    @property
    def brightness(self) -> int | None:
        """Return the brightness."""
        level = self._level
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

    @property
    def _level(self) -> int | None:
        return self.coordinator.data.level if self.coordinator.data else None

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
        return {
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
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the lamp on."""
        coordinator = self.coordinator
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
        if level is None:
            await coordinator.async_turn_on_max()
        elif (
            self.color_mode is ColorMode.RGBWW
            and coordinator.data
            and coordinator.data.channels
        ):
            # As in version 1, RGBWW lamps get level and colour together.
            await coordinator.async_set_channels(coordinator.data.channels, level)
        else:
            await coordinator.async_set_level(level)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the lamp off."""
        await self.coordinator.async_turn_off()
