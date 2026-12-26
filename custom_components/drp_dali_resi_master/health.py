"""Health of a gateway and of its DALI bus."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .resi_client import ResiError
from .resi_gateway import ResiGateway

_LOGGER = logging.getLogger(__name__)

INTERVAL = 60.0
# Pauses between the attempts to see if a problem has already passed: most of them
# last a tenth of a second.
RETRY_DELAYS = (0.5, 1.0, 2.0)


class GatewayHealth(DataUpdateCoordinator[bool | None]):
    """Ask the gateway if the bus works; the data is the confirmed answer.

    The bus has short disturbances that pass by themselves, so a problem counts
    only when it is there twice in a row.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, gateway: ResiGateway
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"DALI bus of {entry.title}",
            update_interval=timedelta(seconds=INTERVAL),
        )
        self._gateway = gateway
        self._last: bool | None = None

    @property
    def reliable(self) -> bool:
        """Return if a lamp that does not answer can be blamed for it."""
        return self.last_update_success and not self._last

    async def _async_update_data(self) -> bool | None:
        previous = self._last
        try:
            self._last = await self._gateway.bus_error()
            for delay in RETRY_DELAYS:
                if not self._last:
                    break
                await asyncio.sleep(delay)
                self._last = await self._gateway.bus_error()
        except ResiError as err:
            self._last = None
            raise UpdateFailed(str(err)) from err
        return self._last and bool(previous)
