"""Constants for the DALI RESI Master (DRP) integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "drp_dali_resi_master"
# Domain of the previous versions, whose entities are taken over.
LEGACY_DOMAIN: Final = "drp_light_dali_master"

CONF_ADDRESS: Final = "address"
CONF_BUS_FAILURE_LEVEL: Final = "bus_failure_level"
CONF_COLOR_MODE: Final = "color_mode"
CONF_DALI: Final = "dali"
CONF_DALI_GROUP: Final = "dali_group"
CONF_FADE_RATE: Final = "fade_rate"
CONF_FADE_TIME: Final = "fade_time"
CONF_GROUPS: Final = "groups"
CONF_LAMPS: Final = "lamps"
CONF_MAX_KELVIN: Final = "max_kelvin"
CONF_MAX_LEVEL: Final = "max_level"
CONF_MIN_KELVIN: Final = "min_kelvin"
CONF_MIN_LEVEL: Final = "min_level"
CONF_POWER_ON_LEVEL: Final = "power_on_level"
CONF_SWITCH: Final = "switch"
CONF_SWITCH_CONSTRAINT: Final = "switch_constraint"
CONF_VERSION: Final = "version"
CONF_WALL_SWITCH_POWER: Final = "wall_switch_power"
CONF_WALL_SWITCHES: Final = "wall_switches"
CONF_ZONES: Final = "zones"

DEFAULT_NAME: Final = "DALI RESI Master"
DEFAULT_PORT: Final = 502
DEFAULT_TIMEOUT: Final = 3.0
DEFAULT_SCAN_INTERVAL: Final = 30
MIN_SCAN_INTERVAL: Final = 5
DEFAULT_MIN_KELVIN: Final = 1000
DEFAULT_MAX_KELVIN: Final = 10000

MAX_ADDRESS: Final = 63
MAX_DALI_GROUP: Final = 15

SUPPORTED_COLOR_MODES: Final = (
    "onoff",
    "brightness",
    "color_temp",
    "rgb",
    "rgbw",
    "rgbww",
)
# Accepted by the version 1 YAML schema but never implemented.
LEGACY_COLOR_MODES: Final = ("unknown", "hs", "xy", "white")
