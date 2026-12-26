"""Base entity: everything belongs to the device of the gateway."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify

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


class NamedDaliEntity(DaliEntity):
    """An entity with its own full name, that does not need the gateway's."""

    def __init__(self, entry: DaliConfigEntry, domain: str, name: str) -> None:
        """Initialise the entity."""
        super().__init__(entry)
        self._attr_name = name
        # Used the first time only, then the one in the registry wins.
        self.entity_id = f"{domain}.{slugify(name)}"

    @property
    def _cached_friendly_name(self) -> tuple[str | None, str | None]:
        """Keep the name of the gateway out of the name shown.

        Home Assistant puts the name of the device before the name of all of its
        entities, but here the device is the gateway. This is not a public hook:
        without it the entities work the same, with a longer name.
        """
        name = self.name if isinstance(self.name, str) else None
        return name, (self.registry_entry and self.registry_entry.name) or name

    @_cached_friendly_name.setter
    def _cached_friendly_name(self, value: object) -> None:
        """Ignore the name computed by Home Assistant."""
