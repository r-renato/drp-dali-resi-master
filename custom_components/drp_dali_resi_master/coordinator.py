"""State of a single DALI lamp."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_SCAN_INTERVAL, STATE_ON
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_ADDRESS,
    CONF_COLOR_MODE,
    CONF_FORCED_DEVICE_TYPE,
    CONF_SWITCH_CONSTRAINT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)
from .resi_client import ResiCommandError, ResiError
from .resi_gateway import MASK, MAX_LEVEL, Query, ResiGateway

_LOGGER = logging.getLogger(__name__)

# Polls without an answer before a lamp that was working becomes unavailable.
MAX_MISSES = 3
# Delay of the check that follows a command or the power-on of a lamp.
VERIFY_DELAY = 2.0
POWER_ON_DELAY = 1.0
# A lamp that has just been powered ignores commands until its control gear has
# started: hold them until it answers, but no longer than this.
POWER_ON_TIMEOUT = 5.0
POWER_ON_POLL = 0.1
# A lamp that did not answer is read again soon, whatever its polling interval,
# and a little less often once it is unavailable.
MISS_RETRY_DELAY = 5.0
UNAVAILABLE_RETRY_DELAY = 30.0
# Times that a query is sent before the lamp is considered silent.
QUERY_ATTEMPTS = 2
# Checks during a fade before the reported level is trusted anyway.
MAX_FADE_CHECKS = 10

STATUS_FADE_RUNNING = 1 << 4

CHANNEL_COUNT = {"rgb": 3, "rgbw": 4, "rgbww": 5}


@dataclass(frozen=True, slots=True)
class LampState:
    """Last known state, in raw DALI values."""

    level: int | None = None
    kelvin: int | None = None
    channels: tuple[int, ...] | None = None
    status: int | None = None


@dataclass(frozen=True, slots=True)
class PendingCommand:
    """A command that the lamp has not confirmed yet."""

    send: Callable[[], Awaitable[LampState]]
    expected: LampState
    fields: tuple[str, ...]

    def confirmed_by(self, state: LampState) -> bool:
        """Return if the values that were sent are the ones read back."""
        for field in self.fields:
            sent, read = getattr(self.expected, field), getattr(state, field)
            if field == "kelvin" and sent and read:
                # The lamps store mirek, so kelvin comes back rounded.
                if abs(1_000_000 / sent - 1_000_000 / read) > 1:
                    return False
            elif sent != read:
                return False
        return True


@dataclass(slots=True)
class LampInfo:
    """Properties that do not change, read once."""

    device_type: int | None = None
    version: int | None = None
    physical_min_level: int | None = None
    max_level: int | None = None


@dataclass(slots=True)
class RuntimeData:
    """Runtime data of a config entry."""

    gateway: ResiGateway
    device_id: str
    lamps: dict[str, LampCoordinator]


type DaliConfigEntry = ConfigEntry[RuntimeData]


class LampCoordinator(DataUpdateCoordinator[LampState]):
    """Poll one lamp and apply the commands sent to it."""

    config_entry: DaliConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DaliConfigEntry,
        subentry: ConfigSubentry,
        gateway: ResiGateway,
    ) -> None:
        """Initialise the coordinator."""
        config = subentry.data
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"DALI lamp {subentry.title}",
            update_interval=timedelta(
                seconds=max(
                    config.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                    MIN_SCAN_INTERVAL,
                )
            ),
        )
        self.gateway = gateway
        self.address: int = config[CONF_ADDRESS]
        self.color_mode: str = config[CONF_COLOR_MODE]
        self.info = LampInfo(device_type=config.get(CONF_FORCED_DEVICE_TYPE))
        self.error_count = 0
        self._constraint: str | None = config.get(CONF_SWITCH_CONSTRAINT)
        self._misses = 0
        self._fade_checks = 0
        # Bumped by every command, so that a poll that was already running
        # cannot overwrite the new state with what it read before.
        self._commands = 0
        # Commands to a lamp are applied in the order they were given.
        self._command_lock = asyncio.Lock()
        self._starting_until: float | None = None
        self._pending: PendingCommand | None = None
        self._cancel_verify: CALLBACK_TYPE | None = None

    @property
    def powered(self) -> bool:
        """Return if the switch that feeds the lamp, if any, is on."""
        return self._constraint is None or self.hass.states.is_state(
            self._constraint, STATE_ON
        )

    @callback
    def async_start(self) -> None:
        """Follow the switch that feeds the lamp."""
        self.config_entry.async_on_unload(self._async_cancel_verify)
        if self._constraint:
            self.config_entry.async_on_unload(
                async_track_state_change_event(
                    self.hass, self._constraint, self._async_constraint_changed
                )
            )

    @callback
    def _async_constraint_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        was_on = old is not None and old.state == STATE_ON
        is_on = new is not None and new.state == STATE_ON
        if was_on == is_on:
            return
        self._misses = 0
        self.async_update_listeners()
        if is_on:
            self._starting_until = self.hass.loop.time() + POWER_ON_TIMEOUT
            self._async_schedule_verify(POWER_ON_DELAY)
        else:
            self._starting_until = None
            self._pending = None
            self._async_cancel_verify()

    @callback
    def _async_schedule_verify(self, delay: float = VERIFY_DELAY) -> None:
        async def _refresh(_now: object) -> None:
            self._cancel_verify = None
            await self.async_refresh()

        self._async_cancel_verify()
        self._cancel_verify = async_call_later(self.hass, delay, _refresh)

    @callback
    def _async_cancel_verify(self) -> None:
        if self._cancel_verify:
            self._cancel_verify()
            self._cancel_verify = None

    async def _async_update_data(self) -> LampState:
        """Read the lamp."""
        if not self.powered:
            return self.data
        commands = self._commands
        try:
            state = await self._async_read()
            if state is not None:
                state = await self._async_confirm(state, commands)
        except ResiError as err:
            self.error_count += 1
            self._async_schedule_verify(UNAVAILABLE_RETRY_DELAY)
            raise UpdateFailed(str(err)) from err
        if commands != self._commands:
            return self.data
        if state is None:
            self.error_count += 1
            self._misses += 1
            if self._misses < MAX_MISSES:
                self._async_schedule_verify(MISS_RETRY_DELAY)
                return self.data
            self._async_schedule_verify(UNAVAILABLE_RETRY_DELAY)
            raise UpdateFailed(f"No answer from DALI address {self.address}")
        self._misses = 0
        return state

    async def _async_confirm(self, state: LampState, commands: int) -> LampState:
        """Repeat once the last command if the lamp did not apply all of it.

        The gateway replies OK before the lamp has obeyed, and a colour command
        is made of many DALI frames: a disturbance on the bus can lose one.
        """
        pending = self._pending
        if pending is None:
            return state
        # A lamp that is fading has received the command; what it shows at the
        # end may have been changed by somebody else in the meantime.
        if (state.status or 0) & STATUS_FADE_RUNNING or pending.confirmed_by(state):
            self._pending = None
            return state
        async with self._command_lock:
            if commands != self._commands:
                return state
            self._pending = None
            _LOGGER.debug(
                "Address %s: read %s instead of %s, repeating the command",
                self.address,
                state,
                pending.expected,
            )
            repeated = await pending.send()
        self._async_schedule_verify()
        return repeated

    async def _async_read(self) -> LampState | None:
        status = await self._async_query(Query.STATUS)
        if status is None:
            return None
        self._starting_until = None
        await self._async_read_info()
        previous = self.data or LampState()
        level = await self._async_query(Query.ACTUAL_LEVEL)
        if level is None:
            return None
        if level == MASK:
            level = previous.level
        level = self._settle_level(status, level, previous.level)

        kelvin, channels = previous.kelvin, previous.channels
        if level != 0:
            try:
                if self.color_mode == "color_temp":
                    kelvin = (
                        await self.gateway.get_kelvin(self.address, poll=True) or kelvin
                    )
                elif count := CHANNEL_COUNT.get(self.color_mode):
                    channels = (
                        await self.gateway.get_channels(self.address, count, poll=True)
                        or channels
                    )
            except ResiCommandError as err:
                self.error_count += 1
                _LOGGER.debug("Colour of address %s not read: %s", self.address, err)
        return LampState(level, kelvin, channels, status)

    def _settle_level(
        self, status: int, level: int | None, target: int | None
    ) -> int | None:
        """Keep showing the target of a fade instead of the levels on the way."""
        if not status & STATUS_FADE_RUNNING:
            self._fade_checks = 0
            return level
        if target is None or self._fade_checks >= MAX_FADE_CHECKS:
            return level
        self._fade_checks += 1
        self._async_schedule_verify()
        return target

    async def _async_read_info(self) -> None:
        """Read once the properties that do not change."""
        info = self.info
        if info.device_type is None:
            info.device_type = await self._async_query(Query.DEVICE_TYPE)
        if info.version is None:
            info.version = await self._async_query(Query.VERSION)
        if info.physical_min_level is None:
            info.physical_min_level = await self._async_query(Query.PHYSICAL_MINIMUM)
        if info.max_level is None:
            info.max_level = await self._async_query(Query.MAX_LEVEL)

    async def _async_query(self, query: Query) -> int | None:
        """Query the lamp; None when it does not give a valid answer."""
        for _ in range(QUERY_ATTEMPTS):
            try:
                answer = await self.gateway.query(self.address, query, poll=True)
            except ResiCommandError as err:
                _LOGGER.debug("Address %s: %s", self.address, err)
                return None
            if answer is not None:
                return answer
        return None

    # Commands

    async def _async_wait_started(self) -> None:
        """Wait for a lamp that has just been powered to answer."""
        while (
            self._starting_until is not None
            and self.hass.loop.time() < self._starting_until
        ):
            if await self._async_read_back(Query.STATUS) is not None:
                break
            await asyncio.sleep(POWER_ON_POLL)
        self._starting_until = None

    async def _async_read_back(self, query: Query) -> int | None:
        """Query the lamp ahead of polling; None without a valid answer."""
        try:
            return await self.gateway.query(self.address, query)
        except ResiCommandError as err:
            _LOGGER.debug("Address %s: %s", self.address, err)
            return None

    async def async_turn_off(self) -> None:
        """Switch the lamp off and check that it obeyed."""

        async def command() -> LampState:
            level = None
            for _ in range(2):
                await self.gateway.off(self.address)
                level = await self._async_read_back(Query.ACTUAL_LEVEL)
                if level in (0, MASK, None):
                    return replace(self._current, level=0)
            return replace(self._current, level=level)

        await self._async_command(command)

    async def async_turn_on_max(self) -> None:
        """Switch the lamp on at its maximum level and check that it obeyed."""

        async def command() -> LampState:
            level = None
            for _ in range(2):
                await self.gateway.recall_max(self.address)
                level = await self._async_read_back(Query.ACTUAL_LEVEL)
                if level == MASK:  # Still lighting up
                    level = self.max_level
                if level:
                    return replace(self._current, level=level)
            _LOGGER.warning(
                "%s (address %s) did not turn on: %s",
                self.name,
                self.address,
                "no answer" if level is None else "its level is still 0",
            )
            return self._current if level is None else replace(self._current, level=0)

        await self._async_command(command)

    async def async_set_level(self, level: int) -> None:
        """Set the level."""

        async def command() -> LampState:
            await self.gateway.set_level(self.address, level)
            return replace(self._current, level=min(level, self.max_level))

        await self._async_command(command, "level")

    async def async_set_kelvin(self, kelvin: int, level: int | None) -> None:
        """Set the colour temperature; without a level keep the current one."""

        async def command() -> LampState:
            target = level or self._current.level or self.max_level
            await self.gateway.set_kelvin(self.address, target, kelvin)
            return replace(
                self._current, level=min(target, self.max_level), kelvin=kelvin
            )

        await self._async_command(command, "level", "kelvin")

    async def async_set_channels(
        self, channels: tuple[int, ...], level: int | None
    ) -> None:
        """Set the colour channels; without a level keep the current one."""

        async def command() -> LampState:
            target = level or self._current.level or self.max_level
            # An RGB lamp may have white and amber too: keep them off.
            sent = (*channels, 0, 0) if len(channels) == 3 else channels
            await self.gateway.set_channels(self.address, target, sent)
            return replace(
                self._current, level=min(target, self.max_level), channels=channels
            )

        await self._async_command(command, "level", "channels")

    @property
    def max_level(self) -> int:
        """Return the maximum level set in the lamp."""
        level = self.info.max_level
        return level if level and level != MASK else MAX_LEVEL

    @property
    def _current(self) -> LampState:
        return self.data or LampState()

    async def _async_command(
        self, command: Callable[[], Awaitable[LampState]], *confirm: str
    ) -> None:
        """Run a command, publish the new state and schedule a check.

        ``confirm`` names the values that the check must find in the lamp.
        """
        self._commands += 1
        try:
            async with self._command_lock:
                await self._async_wait_started()
                state = await command()
                self._fade_checks = 0
                self._pending = (
                    PendingCommand(command, state, confirm) if confirm else None
                )
                self.async_set_updated_data(state)
        except ResiError as err:
            self.error_count += 1
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        finally:
            self._commands += 1
        self._async_schedule_verify()
