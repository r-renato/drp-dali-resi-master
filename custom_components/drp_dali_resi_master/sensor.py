"""Version of the YAML in use, lamps with problems and lamps to be set."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import DOMAIN, SensorEntity
from homeassistant.const import CONF_NAME, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_VERSION
from .coordinator import DaliConfigEntry, LampCoordinator
from .entity import DaliEntity, NamedDaliEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    async_add_entities([LampsWithProblems(entry), LampsToSet(entry)])
    if version := entry.data.get(CONF_VERSION):
        async_add_entities([ConfigurationVersion(entry, version)])


def configuration_version_id(entry: DaliConfigEntry) -> str:
    """Return the unique_id of the sensor."""
    return f"{entry.entry_id}_configuration_version"


def lamps_with_problems_id(entry: DaliConfigEntry) -> str:
    """Return the unique_id of the sensor."""
    return f"{entry.entry_id}_lamps_with_problems"


def lamps_to_set_id(entry: DaliConfigEntry) -> str:
    """Return the unique_id of the sensor."""
    return f"{entry.entry_id}_lamps_to_set"


class ConfigurationVersion(DaliEntity, SensorEntity):
    """The version written in the YAML."""

    _attr_has_entity_name = True
    _attr_translation_key = "configuration_version"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: DaliConfigEntry, version: str) -> None:
        """Initialise the sensor."""
        super().__init__(entry)
        self._attr_unique_id = configuration_version_id(entry)
        self._attr_native_value = version


class LampsWithProblems(NamedDaliEntity, SensorEntity):
    """How many lamps have a problem, and which ones."""

    _attr_icon = "mdi:lightbulb-alert"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: DaliConfigEntry) -> None:
        """Initialise the sensor."""
        super().__init__(entry, DOMAIN, "DALI lamps with problems")
        self._attr_unique_id = lamps_with_problems_id(entry)
        self._lamps = entry.runtime_data.lamps
        self._problems = self._read()

    def _read(self) -> dict[LampCoordinator, tuple[str, ...]]:
        return {lamp: lamp.problems for lamp in self._lamps if lamp.problems}

    async def async_added_to_hass(self) -> None:
        """Follow the lamps."""
        for lamp in self._lamps:
            self.async_on_remove(lamp.async_add_listener(self._async_lamp_updated))

    @callback
    def _async_lamp_updated(self) -> None:
        if (problems := self._read()) != self._problems:
            self._problems = problems
            self.async_write_ha_state()

    @property
    def native_value(self) -> int:
        """Return how many."""
        return len(self._problems)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which ones and why."""
        names = {lamp.config[CONF_NAME]: why for lamp, why in self._problems.items()}
        return {
            "lamps": list(names),
            "reasons": {name: list(why) for name, why in names.items()},
        }


class LampsToSet(NamedDaliEntity, SensorEntity):
    """How many lamps are not set as written in the YAML, and which ones."""

    _attr_icon = "mdi:lightbulb-cog"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: DaliConfigEntry) -> None:
        """Initialise the sensor."""
        super().__init__(entry, DOMAIN, "DALI lamps different from YAML")
        self._attr_unique_id = lamps_to_set_id(entry)
        self._lamps = [
            lamp for lamp in entry.runtime_data.lamps if lamp.wanted_settings
        ]
        self._read()

    def _read(self) -> None:
        differences: dict[str, dict[str, Any]] = {}
        not_read: list[str] = []
        for lamp in self._lamps:
            name = lamp.config[CONF_NAME]
            if different := lamp.setting_differences:
                differences[name] = different
            if lamp.wanted_settings.keys() - lamp.settings.keys():
                not_read.append(name)
        self._attr_native_value = len(differences)
        self._attr_extra_state_attributes = {
            "lamps": list(differences),
            "differences": differences,
            # They have no power, or did not answer: nothing is known.
            "not_read": not_read,
        }

    async def async_added_to_hass(self) -> None:
        """Follow the lamps."""
        for lamp in self._lamps:
            self.async_on_remove(lamp.async_add_listener(self._async_lamp_updated))

    @callback
    def _async_lamp_updated(self) -> None:
        before = self._attr_extra_state_attributes
        self._read()
        if self._attr_extra_state_attributes != before:
            self.async_write_ha_state()
