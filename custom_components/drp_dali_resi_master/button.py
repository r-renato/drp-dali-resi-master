"""Button that writes in the lamps the settings of the YAML."""

from __future__ import annotations

from homeassistant.components.button import DOMAIN, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import DaliConfigEntry
from .entity import NamedDaliEntity
from .lamp_settings import async_apply_all


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the button."""
    async_add_entities([ApplySettings(entry)])


def apply_settings_id(entry: DaliConfigEntry) -> str:
    """Return the unique_id of the button."""
    return f"{entry.entry_id}_apply_settings"


class ApplySettings(NamedDaliEntity, ButtonEntity):
    """Write in the lamps what is different from the YAML."""

    _attr_icon = "mdi:lightbulb-cog"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: DaliConfigEntry) -> None:
        """Initialise the button."""
        super().__init__(entry, DOMAIN, "DALI apply YAML settings")
        self._attr_unique_id = apply_settings_id(entry)
        self._lamps = entry.runtime_data.lamps

    async def async_press(self) -> None:
        """Write the settings."""
        await async_apply_all(self._lamps)
