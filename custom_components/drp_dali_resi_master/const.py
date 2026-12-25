"""Constants for the DALI RESI Master (DRP) integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "drp_dali_resi_master"
# Domain of the previous versions, whose entities are taken over.
LEGACY_DOMAIN: Final = "drp_light_dali_master"

MANUFACTURER: Final = "RESI"
MODEL: Final = "DALI ETH"

SUBENTRY_LAMP: Final = "lamp"

CONF_ADDRESS: Final = "address"
CONF_COLOR_MODE: Final = "color_mode"
CONF_DALI_DEVICE: Final = "dali_device"
CONF_FORCED_DEVICE_TYPE: Final = "forced_device_type"
CONF_MAX_KELVIN: Final = "max_kelvin"
CONF_MIN_KELVIN: Final = "min_kelvin"
CONF_SWITCH_CONSTRAINT: Final = "switch_constraint"

DEFAULT_NAME: Final = "RESI DALI ETH Master"
DEFAULT_PORT: Final = 502
DEFAULT_TIMEOUT: Final = 3.0
DEFAULT_SCAN_INTERVAL: Final = 30
MIN_SCAN_INTERVAL: Final = 5

DEFAULT_MIN_KELVIN: Final = 2700
DEFAULT_MAX_KELVIN: Final = 6500
# Range that version 1 hard-coded for every lamp; kept for imported lamps.
LEGACY_MIN_KELVIN: Final = 1000
LEGACY_MAX_KELVIN: Final = 10000

MAX_ADDRESS: Final = 63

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
