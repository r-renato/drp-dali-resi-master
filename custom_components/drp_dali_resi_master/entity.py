"""Base entity: everything belongs to the device of the gateway."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import DaliConfigEntry


class DaliEntity(Entity):
    """An entity of a RESI DALI gateway."""

    _attr_should_poll = False

    def __init__(self, entry: DaliConfigEntry) -> None:
        """Initialise the entity."""
        self._entry_id = entry.entry_id
        self._metadata = entry.runtime_data.metadata

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info for device registry."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=self._metadata.name,
            manufacturer=self._metadata.manufacturer,
            model=self._metadata.model,
            sw_version=self._metadata.firmware,
            configuration_url=self._metadata.configuration_url,
        )
