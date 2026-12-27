"""The settings stored in a lamp, compared with those written in the YAML.

They are written only on request, and the DALI groups never: the wall switches
depend on them.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Any, Final

from homeassistant.const import CONF_NAME, STATE_ON
from homeassistant.exceptions import HomeAssistantError
import voluptuous as vol

from .const import (
    CONF_BUS_FAILURE_LEVEL,
    CONF_FADE_RATE,
    CONF_FADE_TIME,
    CONF_GROUPS,
    CONF_MAX_LEVEL,
    CONF_MIN_LEVEL,
    CONF_POWER_ON_LEVEL,
    DOMAIN,
    MAX_DALI_GROUP,
)
from .resi_client import ResiCommandError, ResiError
from .resi_gateway import Query, Store

if TYPE_CHECKING:
    from collections.abc import Collection

    from .coordinator import LampCoordinator

# Times that a setting is written before giving up.
WRITE_ATTEMPTS = 6
# Settings asked in vain, twice each, to a lamp that never answered.
MAX_SILENCES = 2

DONE = "done"
INCOMPLETE = "incomplete"
NO_POWER = "no_power"
NO_ANSWER = "no_answer"

_LOGGER = logging.getLogger(__name__)

_LEVELS: Final = (
    CONF_MIN_LEVEL,
    CONF_MAX_LEVEL,
    CONF_POWER_ON_LEVEL,
    CONF_BUS_FAILURE_LEVEL,
)
MASK: Final = 255
# What the value 255 means: the last level, or the one of that moment.
LAST: Final = "last"
KEEP: Final = "keep"

# The only values a lamp can store (IEC 62386-102), by code.
FADE_TIMES: Final = (
    *(0, 0.7, 1.0, 1.4, 2.0, 2.8, 4.0, 5.7),
    *(8.0, 11.3, 16.0, 22.6, 32.0, 45.3, 64.0, 90.5),
)
FADE_RATES: Final = (None, 358, 253, 179, 127, 89, 63, 45, 32, 22, 16, 11, 8, 6, 4, 3)


def _one_of(allowed: tuple[float, ...]) -> Any:
    def validate(value: Any) -> float:
        value = vol.Coerce(float)(value)
        if value not in allowed:
            raise vol.Invalid(f"only these values: {', '.join(map(str, allowed))}")
        return next(item for item in allowed if item == value)

    return validate


def _limits(settings: dict[str, Any]) -> dict[str, Any]:
    if settings.get(CONF_MIN_LEVEL, 1) > settings.get(CONF_MAX_LEVEL, 254):
        raise vol.Invalid("min_level must not be higher than max_level")
    return settings


_LEVEL = vol.All(vol.Coerce(int), vol.Range(min=1, max=254))
_LEVEL_OR_OFF = vol.All(vol.Coerce(int), vol.Range(min=0, max=254))
SETTINGS_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional(CONF_MIN_LEVEL): _LEVEL,
            vol.Optional(CONF_MAX_LEVEL): _LEVEL,
            vol.Optional(CONF_POWER_ON_LEVEL): vol.Any(LAST, _LEVEL_OR_OFF),
            vol.Optional(CONF_BUS_FAILURE_LEVEL): vol.Any(KEEP, _LEVEL_OR_OFF),
            vol.Optional(CONF_FADE_TIME): _one_of(FADE_TIMES),
            vol.Optional(CONF_FADE_RATE): _one_of(FADE_RATES[1:]),
            vol.Optional(CONF_GROUPS): vol.All(
                [vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_DALI_GROUP))],
                vol.Unique(),
                sorted,
            ),
        }
    ),
    _limits,
)


def describe(
    *,
    min_level: int | None,
    max_level: int | None,
    power_on_level: int | None,
    bus_failure_level: int | None,
    fade: int | None,
    groups: int | None,
) -> dict[str, Any]:
    """Return what was read from a lamp as it is written in the YAML."""
    settings = {
        CONF_MIN_LEVEL: min_level,
        CONF_MAX_LEVEL: max_level,
        CONF_POWER_ON_LEVEL: LAST if power_on_level == MASK else power_on_level,
        CONF_BUS_FAILURE_LEVEL: (
            KEEP if bus_failure_level == MASK else bus_failure_level
        ),
        CONF_FADE_TIME: None if fade is None else FADE_TIMES[fade >> 4],
        CONF_FADE_RATE: None if fade is None else FADE_RATES[fade & 15],
        CONF_GROUPS: (
            None
            if groups is None
            else [group for group in range(16) if groups >> group & 1]
        ),
    }
    return {key: value for key, value in settings.items() if value is not None}


def compare(
    wanted: dict[str, Any], stored: dict[str, Any], physical_min_level: int | None
) -> dict[str, dict[str, Any]]:
    """Return the settings of the YAML that the lamp has with another value."""
    differences = {
        key: {"yaml": value, "lamp": stored[key]}
        for key, value in wanted.items()
        if key in stored and stored[key] != value
    }
    if (
        CONF_MIN_LEVEL in differences
        and physical_min_level is not None
        and wanted[CONF_MIN_LEVEL] < physical_min_level
    ):
        # The lamp cannot be set as the YAML asks.
        differences[CONF_MIN_LEVEL]["physical_min_level"] = physical_min_level
    return differences


@dataclass(frozen=True, slots=True)
class _Write:
    """How to write a setting and to recognise it in the answer of the lamp."""

    command: Store
    query: Query
    field: str  # Of LampInfo
    value: int
    # Fade time and rate share the same answer.
    shift: int = 0
    mask: int = 0xFF

    def is_done(self, answer: int) -> bool:
        return answer >> self.shift & self.mask == self.value


def _writes(wanted: dict[str, Any]) -> dict[str, _Write]:
    """Return the settings that can be written, the groups are not among them."""
    writes: dict[str, _Write] = {}
    for key, value in wanted.items():
        if key == CONF_MAX_LEVEL:
            write = _Write(Store.MAX_LEVEL, Query.MAX_LEVEL, key, value)
        elif key == CONF_MIN_LEVEL:
            write = _Write(Store.MIN_LEVEL, Query.MIN_LEVEL, key, value)
        elif key == CONF_POWER_ON_LEVEL:
            code = MASK if value == LAST else value
            write = _Write(Store.POWER_ON_LEVEL, Query.POWER_ON_LEVEL, key, code)
        elif key == CONF_BUS_FAILURE_LEVEL:
            code = MASK if value == KEEP else value
            write = _Write(Store.BUS_FAILURE_LEVEL, Query.BUS_FAILURE_LEVEL, key, code)
        elif key == CONF_FADE_TIME:
            code = FADE_TIMES.index(value)
            write = _Write(Store.FADE_TIME, Query.FADE, "fade", code, 4, 0x0F)
        elif key == CONF_FADE_RATE:
            code = FADE_RATES.index(value)
            write = _Write(Store.FADE_RATE, Query.FADE, "fade", code, 0, 0x0F)
        else:
            continue
        writes[key] = write
    return writes


async def async_apply(lamp: LampCoordinator) -> dict[str, Any]:
    """Write in a lamp what is different from the YAML; return what happened."""
    try:
        async with lamp.settings_lock:
            return await _async_apply(lamp)
    except ResiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"error": str(err)},
        ) from err


async def _async_apply(lamp: LampCoordinator) -> dict[str, Any]:
    if lamp.power != STATE_ON:
        return {"result": NO_POWER}
    before: dict[str, Any] = {}
    left = _writes(lamp.wanted_settings)
    physical_min_level = lamp.info.physical_min_level or 1
    if CONF_MIN_LEVEL in left and left[CONF_MIN_LEVEL].value < physical_min_level:
        # The lamp cannot do it: it would take its own minimum instead.
        del left[CONF_MIN_LEVEL]
    off = None
    if left.keys() & {CONF_MIN_LEVEL, CONF_MAX_LEVEL}:
        off = await lamp.async_when_off()
    silences: int | None = 0
    # The limits depend on each other: the one refused at first is accepted once
    # the other has changed.
    for _ in range(WRITE_ATTEMPTS):
        for key, write in list(left.items()):
            try:
                old, new = await lamp.gateway.store(
                    lamp.address, write.command, write.value, write.query, write.is_done
                )
            except ResiCommandError as err:
                _LOGGER.debug("Address %s: %s", lamp.address, err)
                continue
            if old is None:
                if silences is not None:
                    silences += 1
                    if silences == MAX_SILENCES:
                        return {"result": NO_ANSWER}
                continue
            silences = None
            if key not in before and not write.is_done(old):
                before[key] = _read(write.field, old)[key]
            if (
                off is not None
                and old != new
                and key in (CONF_MIN_LEVEL, CONF_MAX_LEVEL)
            ):
                off = await lamp.async_stay_off(off)
            if new is not None:
                setattr(lamp.info, write.field, new)
                if write.is_done(new):
                    del left[key]
        if not left:
            break
    lamp.async_settings_written()
    written = {
        key: {"before": value, "now": lamp.wanted_settings[key]}
        for key, value in before.items()
        if key not in left
    }
    if written:
        _LOGGER.info("%s: written %s", lamp.config[CONF_NAME], written)
    differences = lamp.setting_differences
    return {
        "result": (INCOMPLETE if left or differences.keys() - {CONF_GROUPS} else DONE),
        "written": written,
        "still_different": differences,
    }


def _read(field: str, value: int) -> dict[str, Any]:
    """Return the value of a field as it is written in the YAML."""
    values: dict[str, int | None] = dict.fromkeys((*_LEVELS, "fade", CONF_GROUPS))
    return describe(**{**values, field: value})


async def async_apply_all(lamps: Collection[LampCoordinator]) -> None:
    """Write the settings of the YAML in all the lamps, one at a time."""
    problems: dict[str, list[str]] = {}
    for lamp in lamps:
        if not lamp.wanted_settings:
            continue
        result = (await async_apply(lamp))["result"]
        if result != DONE:
            problems.setdefault(result, []).append(lamp.config[CONF_NAME])
    async_raise_problems(problems)


def async_raise_problems(problems: dict[str, list[str]]) -> None:
    """Tell which lamps are not as written in the YAML, if any."""
    if problems:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="settings_not_applied",
            translation_placeholders={
                result: ", ".join(problems.get(result, ["-"]))
                for result in (NO_POWER, NO_ANSWER, INCOMPLETE)
            },
        )
