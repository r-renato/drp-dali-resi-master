"""Version of the YAML configuration in use."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_VERSION
from .coordinator import DaliConfigEntry
from .entity import DaliEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensor if the configuration has a version."""
    if version := entry.data.get(CONF_VERSION):
        async_add_entities([ConfigurationVersion(entry, version)])


def configuration_version_id(entry: DaliConfigEntry) -> str:
    """Return the unique_id of the sensor."""
    return f"{entry.entry_id}_configuration_version"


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
