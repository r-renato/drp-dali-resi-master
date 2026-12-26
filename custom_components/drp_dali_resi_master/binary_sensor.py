"""Faults of the lamps, of the DALI bus and of the gateway."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    DOMAIN,
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import CONF_NAME, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import DaliConfigEntry, LampCoordinator
from .entity import NamedDaliEntity
from .health import GatewayHealth

PARALLEL_UPDATES = 0


def lamp_problem_id(lamp_unique_id: str) -> str:
    """Return the unique_id of the problem of a lamp."""
    return f"{lamp_unique_id}_problem"


def bus_problem_id(entry: DaliConfigEntry) -> str:
    """Return the unique_id of the problem of the bus."""
    return f"{entry.entry_id}_bus_problem"


def gateway_connection_id(entry: DaliConfigEntry) -> str:
    """Return the unique_id of the connection."""
    return f"{entry.entry_id}_gateway_connection"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    health = entry.runtime_data.health
    async_add_entities(
        [
            BusProblem(entry, health),
            GatewayConnection(entry, health),
            *(LampProblem(entry, lamp) for lamp in entry.runtime_data.lamps),
        ]
    )


class LampProblem(
    CoordinatorEntity[LampCoordinator], NamedDaliEntity, BinarySensorEntity
):
    """A lamp that does not work, as far as it can tell."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "lamp_problem"

    def __init__(self, entry: DaliConfigEntry, lamp: LampCoordinator) -> None:
        """Initialise the sensor."""
        CoordinatorEntity.__init__(self, lamp)
        NamedDaliEntity.__init__(
            self, entry, DOMAIN, f"{lamp.config[CONF_NAME]} problem"
        )
        self._attr_unique_id = lamp_problem_id(lamp.unique_id)

    @property
    def available(self) -> bool:
        """Stay available: a lamp that does not answer is what it reports."""
        return True

    @property
    def is_on(self) -> bool | None:
        """Return if there is a problem."""
        problems = self.coordinator.problems
        return None if problems is None else bool(problems)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return what is wrong."""
        return {"reasons": list(self.coordinator.problems or ())}


class BusProblem(CoordinatorEntity[GatewayHealth], NamedDaliEntity, BinarySensorEntity):
    """The bus has a short circuit, an overload or no DALI power supply."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: DaliConfigEntry, health: GatewayHealth) -> None:
        """Initialise the sensor."""
        CoordinatorEntity.__init__(self, health)
        NamedDaliEntity.__init__(self, entry, DOMAIN, "DALI bus problem")
        self._attr_unique_id = bus_problem_id(entry)

    @property
    def is_on(self) -> bool | None:
        """Return if there is a problem."""
        return self.coordinator.data


class GatewayConnection(
    CoordinatorEntity[GatewayHealth], NamedDaliEntity, BinarySensorEntity
):
    """The gateway replies."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: DaliConfigEntry, health: GatewayHealth) -> None:
        """Initialise the sensor."""
        CoordinatorEntity.__init__(self, health)
        NamedDaliEntity.__init__(self, entry, DOMAIN, "DALI gateway connection")
        self._attr_unique_id = gateway_connection_id(entry)

    @property
    def available(self) -> bool:
        """Stay available: it is what it reports."""
        return True

    @property
    def is_on(self) -> bool:
        """Return if the gateway replies."""
        return self.coordinator.last_update_success
