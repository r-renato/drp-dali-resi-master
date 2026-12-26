"""Wall switches as events.

The entities only listen: the lamps get the message straight from the switch.
"""

from __future__ import annotations

from homeassistant.components.event import DOMAIN, EventDeviceClass, EventEntity
from homeassistant.const import CONF_NAME, CONF_UNIQUE_ID, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_DALI_GROUP, CONF_WALL_SWITCHES
from .coordinator import DaliConfigEntry, LampCoordinator
from .entity import NamedDaliEntity
from .resi_gateway import BusCommand

PARALLEL_UPDATES = 0

EVENT_PRESSED = "pressed"


def lamp_event_id(lamp_unique_id: str) -> str:
    """Return the unique_id of the event of a lamp."""
    return f"{lamp_unique_id}_wall_switch"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the wall switches and the lamps that they command."""
    async_add_entities(
        WallSwitchEvent(
            entry, config[CONF_NAME], config[CONF_UNIQUE_ID], config[CONF_DALI_GROUP]
        )
        for config in entry.data.get(CONF_WALL_SWITCHES, [])
    )
    for lamp in entry.runtime_data.lamps:
        _async_add_lamp(entry, lamp, async_add_entities)


@callback
def _async_add_lamp(
    entry: DaliConfigEntry,
    lamp: LampCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the event of a lamp once it is known to be in a DALI group."""
    added = False

    @callback
    def check() -> None:
        nonlocal added
        if lamp.dali_groups and not added:
            added = True
            async_add_entities([LampEvent(entry, lamp)])

    check()
    if not added:
        entry.async_on_unload(lamp.async_add_listener(check))


class BusEvent(NamedDaliEntity, EventEntity):
    """Something that is commanded by a wall switch."""

    _attr_device_class = EventDeviceClass.BUTTON
    _attr_translation_key = "wall_switch"

    def __init__(self, entry: DaliConfigEntry, name: str, unique_id: str) -> None:
        """Initialise the event."""
        super().__init__(entry, DOMAIN, name)
        self._attr_event_types = [EVENT_PRESSED]
        self._attr_unique_id = unique_id
        self._bus = entry.runtime_data.bus

    async def async_added_to_hass(self) -> None:
        """Listen to the bus."""
        self.async_on_remove(self._bus.async_listen(self._async_command))

    def _is_for_me(self, command: BusCommand) -> bool:
        raise NotImplementedError

    @callback
    def _async_command(self, command: BusCommand) -> None:
        if not self._is_for_me(command):
            return
        sent = None
        if command.level is not None:
            sent = STATE_ON if command.level else STATE_OFF
        self._trigger_event(
            EVENT_PRESSED, {"command": sent, CONF_DALI_GROUP: command.group}
        )
        self.async_write_ha_state()


class WallSwitchEvent(BusEvent):
    """The wall switches of a DALI group."""

    def __init__(
        self, entry: DaliConfigEntry, name: str, unique_id: str, group: int
    ) -> None:
        """Initialise the event."""
        super().__init__(entry, name, unique_id)
        self._group = group

    def _is_for_me(self, command: BusCommand) -> bool:
        return command.group == self._group


class LampEvent(BusEvent):
    """A lamp commanded by a wall switch."""

    def __init__(self, entry: DaliConfigEntry, lamp: LampCoordinator) -> None:
        """Initialise the event."""
        super().__init__(
            entry,
            f"{lamp.config[CONF_NAME]} wall switch",
            lamp_event_id(lamp.unique_id),
        )
        self._lamp = lamp

    def _is_for_me(self, command: BusCommand) -> bool:
        return bool(self._lamp.is_addressed_by(command))
