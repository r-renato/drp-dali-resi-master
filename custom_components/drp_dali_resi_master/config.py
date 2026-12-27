"""The YAML configuration, the only source of gateways, lamps and groups."""

from __future__ import annotations

from collections.abc import Iterator
import logging
from typing import Any

from homeassistant.const import (
    CONF_HOST,
    CONF_LIGHTS,
    CONF_NAME,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    CONF_SLAVE,
    CONF_TIMEOUT,
    CONF_TYPE,
    CONF_UNIQUE_ID,
)
from homeassistant.helpers import config_validation as cv
import voluptuous as vol

from .const import (
    CONF_ADDRESS,
    CONF_COLOR_MODE,
    CONF_DALI,
    CONF_DALI_GROUP,
    CONF_GROUPS,
    CONF_LAMPS,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    CONF_SWITCH,
    CONF_SWITCH_CONSTRAINT,
    CONF_VERSION,
    CONF_WALL_SWITCH_POWER,
    CONF_WALL_SWITCHES,
    CONF_ZONES,
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    LEGACY_COLOR_MODES,
    MAX_ADDRESS,
    MAX_DALI_GROUP,
    MIN_SCAN_INTERVAL,
    SUPPORTED_COLOR_MODES,
)
from .lamp_settings import SETTINGS_SCHEMA

_LOGGER = logging.getLogger(__name__)

_ADDRESS = vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_ADDRESS))
_SCAN_INTERVAL = vol.All(vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL))
_KELVIN = vol.All(vol.Coerce(int), vol.Range(min=1000, max=20000))


def _kelvin_range(lamp: dict[str, Any]) -> dict[str, Any]:
    if lamp[CONF_MIN_KELVIN] >= lamp[CONF_MAX_KELVIN]:
        raise vol.Invalid("min_kelvin must be lower than max_kelvin")
    return lamp


_LAMP_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(CONF_NAME): cv.string,
            vol.Required(CONF_UNIQUE_ID): cv.string,
            vol.Required(CONF_ADDRESS): _ADDRESS,
            vol.Required(CONF_COLOR_MODE): vol.In(SUPPORTED_COLOR_MODES),
            vol.Optional(CONF_SCAN_INTERVAL): _SCAN_INTERVAL,
            vol.Optional(CONF_MIN_KELVIN, default=DEFAULT_MIN_KELVIN): _KELVIN,
            vol.Optional(CONF_MAX_KELVIN, default=DEFAULT_MAX_KELVIN): _KELVIN,
            vol.Optional(CONF_DALI): SETTINGS_SCHEMA,
        }
    ),
    _kelvin_range,
)
_GROUP_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): cv.string,
        vol.Required(CONF_UNIQUE_ID): cv.string,
        vol.Required(CONF_LAMPS): vol.All(
            cv.ensure_list, [_ADDRESS], vol.Length(min=1), vol.Unique()
        ),
    }
)


def _check_zone(zone: dict[str, Any]) -> dict[str, Any]:
    if zone[CONF_WALL_SWITCH_POWER] and CONF_SWITCH not in zone:
        raise vol.Invalid(f"zone {zone[CONF_NAME]}: wall_switch_power needs a switch")
    addresses = {lamp[CONF_ADDRESS] for lamp in zone[CONF_LAMPS]}
    for group in zone[CONF_GROUPS]:
        if missing := set(group[CONF_LAMPS]) - addresses:
            raise vol.Invalid(
                f"group {group[CONF_NAME]}: lamps {sorted(missing)} are not in"
                f" zone {zone[CONF_NAME]}"
            )
    return zone


_ZONE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(CONF_NAME): cv.string,
            # With a unique_id the zone gets a light for all of its lamps.
            vol.Optional(CONF_UNIQUE_ID): cv.string,
            vol.Optional(CONF_SWITCH): cv.entity_id,
            vol.Optional(CONF_WALL_SWITCH_POWER, default=False): cv.boolean,
            vol.Required(CONF_LAMPS): vol.All(
                cv.ensure_list, [_LAMP_SCHEMA], vol.Length(min=1)
            ),
            vol.Optional(CONF_GROUPS, default=list): vol.All(
                cv.ensure_list, [_GROUP_SCHEMA]
            ),
        }
    ),
    _check_zone,
)
# A wall switch talks to a DALI group: its name is only known here.
_WALL_SWITCH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): cv.string,
        vol.Required(CONF_UNIQUE_ID): cv.string,
        vol.Required(CONF_DALI_GROUP): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=MAX_DALI_GROUP)
        ),
    }
)
_GATEWAY_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        vol.Optional(CONF_VERSION): cv.string,
        vol.Required(CONF_HOST): vol.All(cv.string, vol.Strip, vol.Lower),
        vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port,
        vol.Optional(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): cv.socket_timeout,
        vol.Optional(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): _SCAN_INTERVAL,
        vol.Optional(CONF_LAMPS, default=list): vol.All(cv.ensure_list, [_LAMP_SCHEMA]),
        vol.Optional(CONF_ZONES, default=list): vol.All(cv.ensure_list, [_ZONE_SCHEMA]),
        vol.Optional(CONF_WALL_SWITCHES, default=list): vol.All(
            cv.ensure_list, [_WALL_SWITCH_SCHEMA]
        ),
    }
)

# The flat list of lights used up to version 3.0.
_OLD_LIGHT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Required(CONF_SLAVE): _ADDRESS,
        vol.Optional("forced_device_type"): cv.positive_int,
        vol.Optional(CONF_SWITCH_CONSTRAINT): cv.string,
        vol.Optional(
            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
        ): cv.positive_int,
        vol.Optional(CONF_COLOR_MODE, default="onoff"): vol.In(
            (*SUPPORTED_COLOR_MODES, *LEGACY_COLOR_MODES)
        ),
    }
)
_OLD_GATEWAY_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        vol.Required(CONF_HOST): vol.All(cv.string, vol.Strip, vol.Lower),
        vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port,
        vol.Optional(CONF_TYPE): vol.In(["tcp"]),
        vol.Optional("dali_device"): cv.string,
        vol.Optional(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): cv.socket_timeout,
        vol.Required(CONF_LIGHTS): vol.All(cv.ensure_list, [_OLD_LIGHT_SCHEMA]),
    }
)


def _gateway(value: Any) -> dict[str, Any]:
    """Validate one gateway, in the current or in the old format."""
    if isinstance(value, dict) and CONF_LIGHTS in value:
        gateway = _OLD_GATEWAY_SCHEMA(value)
        gateway.pop(CONF_TYPE, None)
        gateway.pop("dali_device", None)
        lamps = [_convert_old_light(light) for light in gateway.pop(CONF_LIGHTS)]
        return {
            **gateway,
            CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
            CONF_LAMPS: lamps,
            CONF_ZONES: [],
            CONF_WALL_SWITCHES: [],
            CONF_LIGHTS: True,
        }
    return _GATEWAY_SCHEMA(value)


def _convert_old_light(light: dict[str, Any]) -> dict[str, Any]:
    """Convert a light, keeping the unique_id that version 1 gave it."""
    color_mode = light[CONF_COLOR_MODE]
    if color_mode not in SUPPORTED_COLOR_MODES:
        _LOGGER.warning(
            "Lamp %s: color mode %s was never implemented, using brightness",
            light[CONF_NAME],
            color_mode,
        )
        color_mode = "brightness"
    legacy_id = f"{light[CONF_NAME]}_{light[CONF_SLAVE]}".lower().replace(" ", "_")
    lamp = {
        CONF_NAME: light[CONF_NAME],
        CONF_UNIQUE_ID: light.get(CONF_UNIQUE_ID, legacy_id),
        CONF_ADDRESS: light[CONF_SLAVE],
        CONF_COLOR_MODE: color_mode,
        CONF_SCAN_INTERVAL: max(light[CONF_SCAN_INTERVAL], MIN_SCAN_INTERVAL),
        CONF_MIN_KELVIN: DEFAULT_MIN_KELVIN,
        CONF_MAX_KELVIN: DEFAULT_MAX_KELVIN,
    }
    if light.get(CONF_SWITCH_CONSTRAINT):
        lamp[CONF_SWITCH] = light[CONF_SWITCH_CONSTRAINT]
    return lamp


def _merge(gateways: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join the blocks of the same gateway and look for duplicates."""
    merged: dict[tuple[str, int], dict[str, Any]] = {}
    for gateway in gateways:
        key = (gateway[CONF_HOST], gateway[CONF_PORT])
        if key in merged:
            merged[key][CONF_LAMPS] += gateway[CONF_LAMPS]
            merged[key][CONF_ZONES] += gateway[CONF_ZONES]
            merged[key][CONF_WALL_SWITCHES] += gateway[CONF_WALL_SWITCHES]
        else:
            merged[key] = gateway
    unique_ids: set[str] = set()
    for gateway in merged.values():
        addresses: set[int] = set()
        for lamp in iter_lamps(gateway):
            if lamp[CONF_ADDRESS] in addresses:
                raise vol.Invalid(f"DALI address {lamp[CONF_ADDRESS]} is used twice")
            addresses.add(lamp[CONF_ADDRESS])
        dali_groups: set[int] = set()
        for switch in gateway[CONF_WALL_SWITCHES]:
            if switch[CONF_DALI_GROUP] in dali_groups:
                raise vol.Invalid(
                    f"wall switch {switch[CONF_NAME]}: DALI group"
                    f" {switch[CONF_DALI_GROUP]} is used twice"
                )
            dali_groups.add(switch[CONF_DALI_GROUP])
        for unique_id in (
            *iter_unique_ids(gateway),
            *(switch[CONF_UNIQUE_ID] for switch in gateway[CONF_WALL_SWITCHES]),
        ):
            if unique_id in unique_ids:
                raise vol.Invalid(f"unique_id {unique_id} is used twice")
            unique_ids.add(unique_id)
    return list(merged.values())


GATEWAYS_SCHEMA = vol.All(cv.ensure_list, [_gateway], _merge)


def iter_lamps(gateway: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Return all the lamps of a gateway."""
    yield from gateway[CONF_LAMPS]
    for zone in gateway[CONF_ZONES]:
        yield from zone[CONF_LAMPS]


def iter_unique_ids(gateway: dict[str, Any]) -> Iterator[str]:
    """Return the unique_id of each light of a gateway."""
    for lamp in iter_lamps(gateway):
        yield lamp[CONF_UNIQUE_ID]
    for zone in gateway[CONF_ZONES]:
        if CONF_UNIQUE_ID in zone:
            yield zone[CONF_UNIQUE_ID]
        for group in zone[CONF_GROUPS]:
            yield group[CONF_UNIQUE_ID]
