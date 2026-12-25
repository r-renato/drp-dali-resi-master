"""The relay that feeds the lamps of a zone."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Collection
from typing import TYPE_CHECKING

from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import LampCoordinator

# Time given to the relay to report that it is on.
RELAY_TIMEOUT = 10.0


def _power(state: State | None) -> str:
    if state is None or state.state not in (STATE_ON, STATE_OFF):
        return STATE_UNKNOWN
    return state.state


class PowerSupply:
    """Follow a relay, and switch it on when a lamp is needed."""

    def __init__(self, hass: HomeAssistant, entity_id: str) -> None:
        """Initialise the supply."""
        self.hass = hass
        self.entity_id = entity_id
        self.lamps: list[LampCoordinator] = []
        self._lock = asyncio.Lock()
        self._on = asyncio.Event()
        # Lamps that somebody is about to turn on.
        self._wanted: Counter[LampCoordinator] = Counter()

    @property
    def state(self) -> str:
        """Return on, off or unknown."""
        return _power(self.hass.states.get(self.entity_id))

    @property
    def starting(self) -> bool:
        """Return if the relay is being switched on from here."""
        return self._lock.locked()

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Follow the relay."""
        if self.state == STATE_ON:
            self._on.set()
        return async_track_state_change_event(
            self.hass, self.entity_id, self._async_changed
        )

    @callback
    def _async_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = _power(event.data["old_state"]), _power(event.data["new_state"])
        if old == new:
            return
        for lamp in self.lamps:
            lamp.async_power_changed(old, new)
        if new == STATE_ON:
            self._on.set()
        else:
            self._on.clear()

    async def async_turn_on(self, lamps: Collection[LampCoordinator]) -> None:
        """Switch the relay on, if needed, to use these lamps.

        The other lamps that light up by themselves with the power are switched
        off, but only when the relay was switched on from here.
        """
        self._wanted.update(lamps)
        try:
            async with self._lock:
                state = self.state
                if state == STATE_ON:
                    return
                if state != STATE_OFF:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="power_unavailable",
                        translation_placeholders={"entity": self.entity_id},
                    )
                await self.hass.services.async_call(
                    split_entity_id(self.entity_id)[0],
                    SERVICE_TURN_ON,
                    {ATTR_ENTITY_ID: self.entity_id},
                    blocking=True,
                )
                try:
                    async with asyncio.timeout(RELAY_TIMEOUT):
                        await self._on.wait()
                except TimeoutError as err:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="power_failed",
                        translation_placeholders={"entity": self.entity_id},
                    ) from err
                for lamp in self.lamps:
                    if not self._wanted[lamp]:
                        lamp.async_keep_off()
        finally:
            self._wanted.subtract(lamps)
