"""Listen to the wall switches, which talk to the lamps on the DALI bus.

The gateway keeps the messages seen on the bus in a ring buffer. Every read
removes the oldest one; when there is none left the last one is repeated.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from contextlib import suppress
import logging

from homeassistant.const import CONF_NAME, STATE_OFF, STATE_ON
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .coordinator import DaliConfigEntry, LampCoordinator, async_turn_on_lamps
from .power import PowerSupply
from .resi_client import ResiError
from .resi_gateway import BusCommand, ResiGateway, decode_frame

_LOGGER = logging.getLogger(__name__)

INTERVAL = 0.5
ERROR_DELAY = 5.0
# After a longer silence the messages in the buffer are history: they must not
# switch anything on.
STALE_AFTER = 5.0
# A switch can repeat its message while it is touched: it is still one touch.
REPEAT_TIME = 1.0
# How long to wait for the messages that are still in the buffer.
CATCH_UP_TIMEOUT = 3.0


class BusMonitor:
    """Follow the commands that others send on the bus."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DaliConfigEntry,
        gateway: ResiGateway,
        lamps: Iterable[LampCoordinator],
    ) -> None:
        """Initialise the monitor."""
        self.hass = hass
        self._entry = entry
        self._gateway = gateway
        self._lamps = list(lamps)
        self._listeners: list[Callable[[BusCommand], None]] = []
        self._touch: tuple[BusCommand, float] | None = None
        self._wake = asyncio.Event()
        self._waiting: list[asyncio.Future[None]] = []

    async def async_catch_up(self) -> bool:
        """Handle the messages already seen on the bus; return if it was done."""
        done = self.hass.loop.create_future()
        self._waiting.append(done)
        self._wake.set()
        try:
            async with asyncio.timeout(CATCH_UP_TIMEOUT):
                await done
        except TimeoutError:
            return False
        return True

    @callback
    def async_listen(self, listener: Callable[[BusCommand], None]) -> CALLBACK_TYPE:
        """Call a function each time somebody touches a wall switch."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _async_notify(self, command: BusCommand) -> None:
        now = self.hass.loop.time()
        last, self._touch = self._touch, (command, now)
        if last and last[0] == command and now - last[1] < REPEAT_TIME:
            return
        for listener in list(self._listeners):
            listener(command)

    async def run(self) -> None:
        """Read the messages for ever."""
        now = self.hass.loop.time
        last: int | None = None
        live = False
        read_at = now()
        # Who waits is served by the reads that start afterwards.
        served: list[asyncio.Future[None]] = []
        while True:
            served += self._waiting
            self._waiting.clear()
            self._wake.clear()
            try:
                telegrams = await self._gateway.read_ring(last)
            except ResiError as err:
                _LOGGER.debug("Bus messages not read: %s", err)
                await asyncio.sleep(ERROR_DELAY)
                continue
            if now() - read_at > STALE_AFTER:
                live = False
            read_at = now()
            empty = False
            for telegram in telegrams:
                if telegram.counter == last:
                    empty = True
                    break
                last = telegram.counter
                if telegram.received and (
                    command := decode_frame(telegram.bits, telegram.frame)
                ):
                    self._async_handle(command, live)
            if empty:
                live = True
                for done in served:
                    if not done.done():
                        done.set_result(None)
                served.clear()
                with suppress(TimeoutError):
                    async with asyncio.timeout(INTERVAL):
                        await self._wake.wait()

    @callback
    def _async_handle(self, command: BusCommand, live: bool) -> None:
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Command from the bus: %s%s, for %s",
                command,
                "" if live else " (old)",
                ", ".join(
                    f"{lamp.address} {lamp.config[CONF_NAME]} (power {lamp.power})"
                    for lamp in self._lamps
                    if lamp.is_addressed_by(command)
                )
                or "no known lamp",
            )
        if live:
            self._async_notify(command)
        to_power: dict[PowerSupply, list[LampCoordinator]] = {}
        for lamp in self._lamps:
            addressed = lamp.is_addressed_by(command)
            if addressed is False:
                continue
            if lamp.power == STATE_ON:
                # When it is not known if the lamp is in the group, just read it.
                lamp.async_bus_command(command.level if live and addressed else None)
            elif (
                live
                and addressed
                and command.group is not None
                and lamp.wall_switch_power
                and lamp.supply
                and lamp.power == STATE_OFF
            ):
                to_power.setdefault(lamp.supply, []).append(lamp)
        for supply, lamps in to_power.items():
            if not supply.starting:
                self._entry.async_create_background_task(
                    self.hass,
                    self._async_power_on(supply, lamps, command.level),
                    f"{DOMAIN} wall switch",
                )

    async def _async_power_on(
        self, supply: PowerSupply, lamps: list[LampCoordinator], level: int | None
    ) -> None:
        """Do what the wall switch asked, once the lamps have power.

        Without power the lamps did not hear it. The switch may have sent "off",
        as it alternates on and off, but whoever touches it wants light.
        """
        _LOGGER.debug("Wall switch: powering %s", supply.entity_id)
        try:
            await supply.async_turn_on(lamps)
            await async_turn_on_lamps(lamps, level or None)
        except HomeAssistantError as err:
            _LOGGER.warning("Wall switch, %s: %s", supply.entity_id, err)
