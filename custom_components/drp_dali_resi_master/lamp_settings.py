"""The settings stored in a lamp, compared with those written in the YAML.

They are only read: nothing here writes to the lamps.
"""

from __future__ import annotations

from typing import Any, Final

import voluptuous as vol

from .const import (
    CONF_BUS_FAILURE_LEVEL,
    CONF_FADE_RATE,
    CONF_FADE_TIME,
    CONF_GROUPS,
    CONF_MAX_LEVEL,
    CONF_MIN_LEVEL,
    CONF_POWER_ON_LEVEL,
    MAX_DALI_GROUP,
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
