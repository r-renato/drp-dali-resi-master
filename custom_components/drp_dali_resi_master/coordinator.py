"""State of the DALI lamps."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Coroutine
from dataclasses import dataclass, replace
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_NAME,
    CONF_SCAN_INTERVAL,
    CONF_UNIQUE_ID,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_ADDRESS,
    CONF_COLOR_MODE,
    CONF_DALI,
    CONF_MAX_LEVEL,
    CONF_MIN_LEVEL,
    CONF_POWER_ON_LEVEL,
    DOMAIN,
)
from .health import GatewayHealth
from .lamp_settings import compare, describe
from .power import PowerSupply
from .resi_client import Poll, ResiCommandError, ResiError
from .resi_gateway import MASK, MAX_LEVEL, BusCommand, Query, ResiGateway

if TYPE_CHECKING:
    from .bus_monitor import BusMonitor

_LOGGER = logging.getLogger(__name__)

# Polls without an answer before a lamp that was working becomes unavailable.
MAX_MISSES = 3
# Delay of the check that follows a command or the power-on of a lamp.
VERIFY_DELAY = 2.0
POWER_ON_DELAY = 1.0
# How long a group waits for the other lamps once the first one is done.
LATE_LAMP_TIMEOUT = 1.0

# Read once from each lamp. The limits are also needed to check a command.
SETTING_QUERIES = {
    "min_level": Query.MIN_LEVEL,
    "max_level": Query.MAX_LEVEL,
    "power_on_level": Query.POWER_ON_LEVEL,
    "bus_failure_level": Query.BUS_FAILURE_LEVEL,
    "fade": Query.FADE,
}
LIMITS = ("min_level", "max_level")
# A lamp may not know some of them: it is not asked for ever.
SETTING_ATTEMPTS = 3
# Pause after the last command of a wall switch, which repeats it while pressed.
BUS_COMMAND_DELAY = 0.6
# Pause after a wall switch asked for a level, before checking that it was heard.
BUS_LEVEL_DELAY = 0.3
# A wall switch does not change the colour. Reading it keeps the bus busy for more
# than half a second, and another touch in the meantime can be lost: for this long
# after the last touch only the level is read.
BUS_COLOR_PAUSE = 5.0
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

# How long a lamp with power must be silent to be reported as a problem. It is
# longer than the time needed to find out that the whole bus is out of order.
NO_ANSWER_TIME = 180.0
# How long a lit lamp must report a failure: some do it while they switch on.
FAILURE_TIME = 30.0

STATUS_GEAR_FAILURE = 1 << 0
STATUS_LAMP_FAILURE = 1 << 1
STATUS_FADE_RUNNING = 1 << 4

PROBLEM_NO_ANSWER = "no_answer"
PROBLEM_GEAR_FAILURE = "gear_failure"
PROBLEM_LAMP_FAILURE = "lamp_failure"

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
    # Settings: changed only on request, or by another program while this is stopped.
    min_level: int | None = None
    max_level: int | None = None
    power_on_level: int | None = None
    bus_failure_level: int | None = None
    fade: int | None = None


@dataclass(frozen=True, slots=True)
class GatewayMetadata:
    """Identity of a RESI DALI gateway."""

    name: str
    configuration_url: str
    firmware: str | None = None
    manufacturer: str = "RESI Informatik & Automation GmbH"
    model: str = "RESI-DALI-ETH"


@dataclass(frozen=True, slots=True)
class LampGroup:
    """Lamps commanded together, one by one: DALI groups are never used."""

    name: str
    unique_id: str
    lamps: tuple[LampCoordinator, ...]
    supply: PowerSupply | None


@dataclass(slots=True)
class RuntimeData:
    """Runtime data of a config entry."""

    gateway: ResiGateway
    metadata: GatewayMetadata
    lamps: list[LampCoordinator]
    groups: list[LampGroup]
    health: GatewayHealth
    bus: BusMonitor
    save: Callable[[], Awaitable[None]]


type DaliConfigEntry = ConfigEntry[RuntimeData]


class LampCoordinator(DataUpdateCoordinator[LampState]):
    """Poll one lamp and apply the commands sent to it."""

    config_entry: DaliConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DaliConfigEntry,
        gateway: ResiGateway,
        config: dict[str, Any],
        *,
        supply: PowerSupply | None = None,
        wall_switch_power: bool = False,
        dali_groups: int | None = None,
        on_dali_groups: Callable[[int, int], None] | None = None,
    ) -> None:
        """Initialise the coordinator.

        ``dali_groups`` is the bit mask of the DALI groups stored in the lamp, as
        read the last time it had power.
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"DALI lamp {config[CONF_NAME]}",
            update_interval=timedelta(
                seconds=config.get(CONF_SCAN_INTERVAL, entry.data[CONF_SCAN_INTERVAL])
            ),
        )
        self.config = config
        self.gateway = gateway
        self.unique_id: str = config[CONF_UNIQUE_ID]
        self.address: int = config[CONF_ADDRESS]
        self.color_mode: str = config[CONF_COLOR_MODE]
        self.supply = supply
        self.wall_switch_power = wall_switch_power
        self.dali_groups = dali_groups
        self.info = LampInfo()
        self.error_count = 0
        self._setting_attempts: Counter[str] = Counter()
        self._on_dali_groups = on_dali_groups
        self._dali_groups_read = False
        # What is wrong with the lamp, None until it is known. Without power it
        # cannot be checked and stays as it was.
        self.problems: tuple[str, ...] | None = None
        self._reported: dict[str, float] = {}
        self._silent_since: float | None = None
        self._misses = 0
        self._sleepy = False
        self._fade_checks = 0
        self._color_paused_until = 0.0
        # Bumped by every command, so that a poll that was already running
        # cannot overwrite the new state with what it read before.
        self._commands = 0
        # Bumped by the commands that set only the level: each one makes the
        # previous ones useless.
        self._level_orders = 0
        # Commands to a lamp are applied in the order they were given.
        self._command_lock = asyncio.Lock()
        # Set when the power comes back to a lamp that must stay off.
        self._stay_off: int | None = None
        # Only one at a time writes the settings.
        self.settings_lock = asyncio.Lock()
        self._starting_until: float | None = None
        self._pending: PendingCommand | None = None
        self._cancel_verify: CALLBACK_TYPE | None = None
        if supply:
            supply.lamps.append(self)

    @property
    def dimmable(self) -> bool:
        """Return if the lamp has levels between off and on."""
        return self.color_mode != "onoff"

    @property
    def power(self) -> str:
        """Return if the lamp has power: on, off or unknown."""
        return self.supply.state if self.supply else STATE_ON

    @property
    def available(self) -> bool:
        """Return if the lamp can be used; without power it can, as it is off."""
        power = self.power
        if power == STATE_ON:
            return self.last_update_success and self.data is not None
        return power == STATE_OFF

    @property
    def level(self) -> int | None:
        """Return the last known level."""
        if self.power == STATE_OFF:
            return 0
        return self.data.level if self.data else None

    @callback
    def async_start(self) -> None:
        """Clean up when the entry is unloaded."""
        self.config_entry.async_on_unload(self._async_cancel_verify)

    @callback
    def async_power_changed(self, old: str, new: str) -> None:
        """React to the relay that feeds the lamp."""
        self._misses = 0
        self._silent_since = None
        self._commands += 1
        self._pending = None
        self._stay_off = None
        if new == STATE_ON:
            if old == STATE_OFF and self.wanted_settings.get(CONF_POWER_ON_LEVEL) == 0:
                self._stay_off = self._commands
            self._starting_until = self.hass.loop.time() + POWER_ON_TIMEOUT
            if old == STATE_OFF and self.data is None:
                self.async_set_updated_data(LampState(level=0))
            self._async_schedule_verify(POWER_ON_DELAY)
        else:
            self._starting_until = None
            self._async_cancel_verify()
            if new == STATE_OFF:
                self.async_set_updated_data(
                    replace(self._current, level=0, status=None)
                )
        self.async_update_listeners()

    # Commands sent by others on the bus

    def is_addressed_by(self, command: BusCommand) -> bool | None:
        """Return if a command is for this lamp; None if it is not known."""
        if command.lamp is not None:
            return command.lamp == self.address
        if command.group is None:
            return True
        if self.dali_groups is None:
            return None
        return bool(self.dali_groups >> command.group & 1)

    @callback
    def async_bus_command(self, level: int | None) -> None:
        """Take note that somebody else commanded the lamp, then read it.

        Some lamps miss the first message after a pause. When the level is known,
        a lamp that did not reach it gets the command again, alone and once.
        """
        self._stay_off = None
        if not self.last_update_success:
            # It does not answer: it is already tried again from time to time,
            # and waiting for it would delay the others.
            return
        self._commands += 1
        self._pending = None
        self._fade_checks = 0
        self._color_paused_until = self.hass.loop.time() + BUS_COLOR_PAUSE
        if level is not None and self.data is not None:
            level = self._clamp(level)
            state = replace(self.data, level=level)
            # A lamp that is not dimmable never gets a level in between from here.
            if self.dimmable or level in (0, self.max_level):
                self._pending = PendingCommand(
                    lambda: self._async_repeat_level(level), state, ("level",)
                )
            self.async_set_updated_data(state)
            self._async_schedule_verify(BUS_LEVEL_DELAY)
        else:
            self._async_schedule_verify(BUS_COMMAND_DELAY)

    async def _async_repeat_level(self, level: int) -> LampState:
        """Send to this lamp only what it missed of a command for its group."""
        _LOGGER.debug(
            "Wall switch: repeating level %s to %s (address %s)",
            level,
            self.name,
            self.address,
        )
        if level == 0:
            await self.gateway.off(self.address)
        elif self.dimmable:
            await self.gateway.set_level(self.address, level)
        else:
            await self.gateway.recall_max(self.address)
        return replace(self._current, level=level)

    @callback
    def _async_schedule_verify(self, delay: float = VERIFY_DELAY) -> None:
        @callback
        def _refresh(_now: object) -> None:
            self._cancel_verify = None
            self.config_entry.async_create_background_task(
                self.hass, self.async_refresh(), f"{self.name} check"
            )

        self._async_cancel_verify()
        self._cancel_verify = async_call_later(self.hass, delay, _refresh)

    @callback
    def _async_cancel_verify(self) -> None:
        if self._cancel_verify:
            self._cancel_verify()
            self._cancel_verify = None

    async def _async_update_data(self) -> LampState:
        """Read the lamp."""
        if self.power != STATE_ON:
            return self.data
        commands = self._commands
        try:
            # Some lamps fall asleep after a second without messages and miss the
            # next one: they are read one at a time, each of them in one go.
            async with self.gateway.reading.turn(self._priority):
                state = await self._async_read()
            self._async_check_problems(state)
            if state is not None:
                await self._async_check_stay_off()
                state = await self._async_confirm(state, commands)
        except ResiError as err:
            self.error_count += 1
            self._silent_since = None
            self._async_schedule_verify(UNAVAILABLE_RETRY_DELAY)
            raise UpdateFailed(str(err)) from err
        if commands != self._commands and (state or self.last_update_success):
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

    async def _async_check_stay_off(self) -> None:
        """Switch off a lamp that lit up with the power, against its settings.

        Some control gear go to their minimum when the level for that is zero.
        """
        mark, self._stay_off = self._stay_off, None
        if mark is None:
            return
        try:
            await self.async_stay_off(mark)
        except HomeAssistantError as err:
            _LOGGER.debug("Address %s: %s", self.address, err)

    @callback
    def _async_check_problems(self, state: LampState | None) -> None:
        """Look for faults in what was just read."""
        if self.power != STATE_ON:
            return
        problems = self.problems
        now = self.hass.loop.time()
        if state is None:
            if self._silent_since is None or (
                not self.config_entry.runtime_data.health.reliable
            ):
                self._silent_since = now
            elif now - self._silent_since >= NO_ANSWER_TIME:
                problems = (PROBLEM_NO_ANSWER,)
        else:
            self._silent_since = None
            if state.level:
                status = state.status or 0
                self._reported = {
                    problem: self._reported.get(problem, now)
                    for problem, bit in (
                        (PROBLEM_GEAR_FAILURE, STATUS_GEAR_FAILURE),
                        (PROBLEM_LAMP_FAILURE, STATUS_LAMP_FAILURE),
                    )
                    if status & bit
                }
                problems = tuple(
                    problem
                    for problem, since in self._reported.items()
                    if now - since >= FAILURE_TIME or problem in (self.problems or ())
                )
            else:
                # Some lamps report both failures whenever they are off: only a
                # lit lamp can tell, until then what it said last holds.
                self._reported = {}
                problems = tuple(
                    problem
                    for problem in self.problems or ()
                    if problem != PROBLEM_NO_ANSWER
                )
        if problems != self.problems:
            self.problems = problems
            self.async_update_listeners()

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
        # The lamp may be right: a wall switch may have been touched again just
        # before it was read. Do not undo that with the previous command.
        for _ in range(2):
            if not await self.config_entry.runtime_data.bus.async_catch_up():
                # Not known: the command still waits to be confirmed, at the next
                # check.
                self._async_schedule_verify()
                return state
            # Meanwhile the lamp may have fallen asleep again, and would miss the
            # repetition too: a question wakes it up.
            if await self._async_query_once(Query.STATUS) is not None:
                break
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
        pause = self._color_paused_until - self.hass.loop.time()
        if level != 0 and pause > 0:
            has_color = self.color_mode == "color_temp" or (
                self.color_mode in CHANNEL_COUNT
            )
            unknown = kelvin is None and channels is None
            if has_color and unknown and self._cancel_verify is None:
                self._async_schedule_verify(pause)
        elif level != 0:
            try:
                if self.color_mode == "color_temp":
                    kelvin = (
                        await self.gateway.get_kelvin(self.address, poll=Poll.ROUTINE)
                        or kelvin
                    )
                elif count := CHANNEL_COUNT.get(self.color_mode):
                    channels = (
                        await self.gateway.get_channels(
                            self.address, count, poll=Poll.ROUTINE
                        )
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
        await self._async_read_settings()

        if not self._dali_groups_read:
            low = await self._async_query(Query.GROUPS_0_7)
            high = await self._async_query(Query.GROUPS_8_15)
            if low is not None and high is not None:
                self._dali_groups_read = True
                self.dali_groups = high << 8 | low
                if self._on_dali_groups:
                    self._on_dali_groups(self.address, self.dali_groups)

    async def _async_read_settings(self) -> None:
        """Read once the settings, trusting only a value read twice."""
        for name, query in SETTING_QUERIES.items():
            if (
                getattr(self.info, name) is not None
                or self._setting_attempts[name] >= SETTING_ATTEMPTS
                # A command waits to be checked: only what is needed for that.
                or (self._pending and name not in LIMITS)
            ):
                continue
            self._setting_attempts[name] += 1
            value = await self._async_query(query)
            if value is not None and value == await self._async_query(query):
                setattr(self.info, name, value)

    def _priority(self) -> Poll:
        """Return how soon the lamp must be read."""
        if self._pending or self.hass.loop.time() < self._color_paused_until:
            return Poll.FIRST if self._sleepy else Poll.SOON
        return Poll.ROUTINE

    async def _async_query(self, query: Query) -> int | None:
        """Query the lamp; None when it does not give a valid answer."""
        for attempt in range(QUERY_ATTEMPTS):
            try:
                answer = await self.gateway.query(
                    self.address, query, poll=Poll.ROUTINE
                )
            except ResiCommandError as err:
                _LOGGER.debug("Address %s: %s", self.address, err)
                return None
            if answer is not None:
                # It misses what comes after a silence, wall switches included.
                self._sleepy |= attempt > 0 and query is Query.STATUS
                return answer
        return None

    # Commands

    async def _async_wait_started(self) -> bool:
        """Wait for a lamp that has just been powered; return if it answers."""
        if self._starting_until is None:
            return self.last_update_success
        while (
            self._starting_until is not None
            and self.hass.loop.time() < self._starting_until
        ):
            if await self._async_read_back(Query.STATUS) is not None:
                self._starting_until = None
                return True
            await asyncio.sleep(POWER_ON_POLL)
        if self._starting_until is None:
            # Polling got the first answer, unless the power went away.
            return self.power == STATE_ON
        self._starting_until = None
        return False

    async def _async_query_once(self, query: Query) -> int | None:
        """Query the lamp once, when nobody is using the wall switches."""
        try:
            return await self.gateway.query(self.address, query, poll=Poll.SOON)
        except ResiCommandError as err:
            _LOGGER.debug("Address %s: %s", self.address, err)
            return None

    async def _async_read_back(self, query: Query) -> int | None:
        """Query the lamp ahead of polling; None without a valid answer."""
        try:
            return await self.gateway.query(self.address, query)
        except ResiCommandError as err:
            _LOGGER.debug("Address %s: %s", self.address, err)
            return None

    async def async_power_on(self) -> None:
        """Switch on the relay that feeds the lamp, if any."""
        if self.supply:
            await self.supply.async_turn_on((self,))

    @callback
    def async_keep_off(self) -> None:
        """Switch the lamp off if it lights up by itself with the power."""
        commands = self._commands

        async def keep_off() -> None:
            if commands != self._commands:
                return
            try:
                await self.async_turn_off()
            except HomeAssistantError as err:
                _LOGGER.debug("Address %s: %s", self.address, err)

        self.config_entry.async_create_background_task(
            self.hass, keep_off(), f"{self.name} keep off"
        )

    async def async_turn_on(self, level: int | None) -> None:
        """Switch the lamp on, at a level if it is dimmable."""
        if level is None or not self.dimmable:
            await self.async_turn_on_max()
        elif self.color_mode == "rgbww" and self.data and self.data.channels:
            # As in version 1, RGBWW lamps get level and colour together.
            await self.async_set_channels(self.data.channels, level)
        else:
            await self.async_set_level(level)

    async def async_turn_off(self) -> None:
        """Switch the lamp off and check that it obeyed."""
        if self.power == STATE_OFF:
            return

        async def command() -> LampState:
            level = None
            for _ in range(2):
                await self.gateway.off(self.address)
                if superseded():
                    break
                level = await self._async_read_back(Query.ACTUAL_LEVEL)
                if level in (0, MASK, None):
                    return replace(self._current, level=0)
            return replace(self._current, level=level or 0)

        superseded = self._order_level()
        await self._async_command(command, superseded=superseded)

    async def async_turn_on_max(self) -> None:
        """Switch the lamp on at its maximum level and check that it obeyed."""

        async def command() -> LampState:
            level = None
            for _ in range(2):
                await self.gateway.recall_max(self.address)
                if superseded():
                    return self._current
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

        superseded = self._order_level()
        await self._async_command(command, superseded=superseded)

    async def async_set_level(self, level: int) -> None:
        """Set the level."""

        async def command() -> LampState:
            await self.gateway.set_level(self.address, level)
            return replace(self._current, level=self._clamp(level))

        await self._async_command(command, "level", superseded=self._order_level())

    async def async_set_kelvin(self, kelvin: int, level: int | None) -> None:
        """Set the colour temperature; without a level keep the current one."""

        async def command() -> LampState:
            target = level or self._current.level or self.max_level
            await self.gateway.set_kelvin(self.address, target, kelvin)
            return replace(self._current, level=self._clamp(target), kelvin=kelvin)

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
            return replace(self._current, level=self._clamp(target), channels=channels)

        await self._async_command(command, "level", "channels")

    @callback
    def _order_level(self) -> Callable[[], bool]:
        """Register a level command; return if a newer one has replaced it."""
        self._level_orders += 1
        order = self._level_orders
        return lambda: order != self._level_orders

    @property
    def wanted_settings(self) -> dict[str, Any]:
        """Return the settings written in the YAML."""
        return self.config.get(CONF_DALI) or {}

    @property
    def settings(self) -> dict[str, Any]:
        """Return the settings read from the lamp, named as in the YAML."""
        info = self.info
        return describe(
            min_level=info.min_level,
            max_level=info.max_level,
            power_on_level=info.power_on_level,
            bus_failure_level=info.bus_failure_level,
            fade=info.fade,
            groups=self.dali_groups,
        )

    @property
    def setting_differences(self) -> dict[str, dict[str, Any]]:
        """Return the settings that are not as written in the YAML."""
        return compare(
            self.wanted_settings, self.settings, self.info.physical_min_level
        )

    async def async_when_off(self) -> int | None:
        """Return a mark for ``async_stay_off`` if the lamp is off, or None."""
        commands = self._commands
        return commands if await self._async_query(Query.ACTUAL_LEVEL) == 0 else None

    async def async_stay_off(self, mark: int) -> int | None:
        """Switch off a lamp that lit up by itself; return the new mark.

        Some control gear go to their minimum when it changes, or with the power.
        If somebody has commanded the lamp since the mark, it is left
        as it is, and there is no mark any more.
        """
        level = await self._async_query(Query.ACTUAL_LEVEL)
        if mark != self._commands:
            return None
        if not level:
            return mark
        # A wall switch may have been touched just now.
        if not await self.config_entry.runtime_data.bus.async_catch_up():
            return None
        if mark != self._commands:
            return None
        _LOGGER.debug("Address %s: it lit up by itself, switching it off", self.address)
        await self.async_turn_off()
        return self._commands

    @callback
    def async_settings_written(self) -> None:
        """Show the new settings, and read the lamp: its light may have changed."""
        self.async_update_listeners()
        self._async_schedule_verify()

    @property
    def max_level(self) -> int:
        """Return the maximum level set in the lamp; the YAML until it is read."""
        level = self.info.max_level or self.wanted_settings.get(CONF_MAX_LEVEL)
        return level if level and level != MASK else MAX_LEVEL

    @property
    def min_level(self) -> int:
        """Return the minimum level set in the lamp; the YAML until it is read."""
        level = self.info.min_level or self.wanted_settings.get(CONF_MIN_LEVEL) or 1
        return min(level, self.max_level)

    def _clamp(self, level: int) -> int:
        """Return the level that the lamp will take."""
        return min(max(level, self.min_level), self.max_level) if level else 0

    def to_level(self, brightness: int) -> int:
        """Convert 0-255 to the levels of this lamp, from its minimum to its maximum.

        A value that is not zero never switches the lamp off.
        """
        steps = self.max_level - self.min_level + 1
        return self._clamp(
            max(1, self.min_level - 1 + round(brightness * steps / 255))
            if brightness
            else 0
        )

    @property
    def brightness(self) -> int | None:
        """Return the level as 0-255, inside the minimum and maximum of the lamp."""
        if not (level := self.level):
            return level
        steps = self.max_level - self.min_level + 1
        return round((self._clamp(level) - self.min_level + 1) * 255 / steps)

    @property
    def _current(self) -> LampState:
        return self.data or LampState()

    async def _async_command(
        self,
        command: Callable[[], Awaitable[LampState]],
        *confirm: str,
        superseded: Callable[[], bool] = lambda: False,
    ) -> None:
        """Run a command, publish the new state and schedule a check.

        ``confirm`` names the values that the check must find in the lamp. The
        command is dropped when it is ``superseded`` while it waits or runs.
        """
        self._commands += 1
        try:
            async with self._command_lock:
                answers = await self._async_wait_started()
                if superseded():
                    return
                state = await command()
                if superseded():
                    return
                self._fade_checks = 0
                self._pending = None
                # The state of a lamp that does not answer stays unknown.
                if answers:
                    if confirm:
                        self._pending = PendingCommand(command, state, confirm)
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


async def async_turn_on_lamps(
    lamps: Collection[LampCoordinator], level: int | None
) -> None:
    """Turn on some lamps that have power, at a DALI level."""
    await _async_all(lamps, lambda lamp: lamp.async_turn_on(level))


async def async_dim_lamps(
    lamps: Collection[LampCoordinator], brightness: int | None
) -> None:
    """Turn on some lamps that have power, each one inside its own limits."""
    await _async_all(
        lamps,
        lambda lamp: lamp.async_turn_on(
            None if brightness is None else lamp.to_level(brightness)
        ),
    )


async def async_turn_off_lamps(lamps: Collection[LampCoordinator]) -> None:
    """Turn off some lamps."""
    await _async_all(lamps, lambda lamp: lamp.async_turn_off())


async def _async_all(
    lamps: Collection[LampCoordinator],
    command: Callable[[LampCoordinator], Coroutine[Any, Any, None]],
) -> None:
    """Command the lamps together.

    The requests queue on the gateway in order, so every lamp gets its command
    before the first one is checked. A lamp that takes much longer than the
    others, or never answers, goes on in the background. It fails only if it
    fails for all.
    """
    tasks = [
        lamp.config_entry.async_create_background_task(
            lamp.hass, command(lamp), f"{lamp.name} command"
        )
        for lamp in lamps
    ]
    done, late = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    if late:
        more, late = await asyncio.wait(late, timeout=LATE_LAMP_TIMEOUT)
        done |= more
    errors = [error for task in done if (error := task.exception())]
    if len(errors) == len(tasks):
        raise errors[0]
    for task in late:
        task.add_done_callback(_log_failure)
    for task in done:
        _log_failure(task)


def _log_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()):
        _LOGGER.warning("Command to a group: %s", error)
