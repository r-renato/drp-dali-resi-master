"""DALI lamps behind a RESI DALI Ethernet gateway."""

from __future__ import annotations

from collections.abc import Iterable
import logging
from typing import Any

from homeassistant.config_entries import SOURCE_IMPORT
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
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType
import voluptuous as vol

from .const import (
    CONF_COLOR_MODE,
    CONF_DALI_DEVICE,
    CONF_FORCED_DEVICE_TYPE,
    CONF_SWITCH_CONSTRAINT,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DOMAIN,
    LEGACY_COLOR_MODES,
    LEGACY_DOMAIN,
    MANUFACTURER,
    MAX_ADDRESS,
    MODEL,
    SUBENTRY_LAMP,
    SUPPORTED_COLOR_MODES,
)
from .coordinator import DaliConfigEntry, LampCoordinator, RuntimeData
from .resi_client import ResiClient, ResiConnectionError, ResiError
from .resi_gateway import ResiGateway

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.LIGHT]

# The version 1 YAML, only read to import it into config entries.
_LIGHT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Required(CONF_SLAVE): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=MAX_ADDRESS)
        ),
        vol.Optional(CONF_FORCED_DEVICE_TYPE): cv.positive_int,
        vol.Optional(CONF_SWITCH_CONSTRAINT): cv.string,
        vol.Optional(
            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
        ): cv.positive_int,
        vol.Optional(CONF_COLOR_MODE, default="onoff"): vol.In(
            (*SUPPORTED_COLOR_MODES, *LEGACY_COLOR_MODES)
        ),
    }
)
_GATEWAY_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        vol.Required(CONF_HOST): cv.string,
        vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port,
        vol.Optional(CONF_TYPE, default="tcp"): vol.In(["tcp"]),
        vol.Optional(CONF_DALI_DEVICE): cv.string,
        vol.Optional(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): cv.socket_timeout,
        vol.Required(CONF_LIGHTS): vol.All(cv.ensure_list, [_LIGHT_SCHEMA]),
    }
)
CONFIG_SCHEMA = vol.Schema(
    {DOMAIN: vol.All(cv.ensure_list, [_GATEWAY_SCHEMA])}, extra=vol.ALLOW_EXTRA
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Import the YAML configuration of version 1."""
    for entry in hass.config_entries.async_entries(LEGACY_DOMAIN):
        # Version 1 could create an empty entry that did nothing.
        if CONF_HOST not in entry.data:
            _LOGGER.info("Removing the empty config entry left by version 1")
            await hass.config_entries.async_remove(entry.entry_id)

    if not (gateways := config.get(DOMAIN)):
        return True

    for gateway in _merge_gateways(gateways):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=gateway
            )
        )
    ir.async_create_issue(
        hass,
        DOMAIN,
        "yaml_imported",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="yaml_imported",
        translation_placeholders={"domain": DOMAIN},
    )
    return True


def _merge_gateways(gateways: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join the YAML blocks that describe the same gateway."""
    merged: dict[tuple[str, int], dict[str, Any]] = {}
    for gateway in gateways:
        key = (gateway[CONF_HOST].lower(), gateway[CONF_PORT])
        if key in merged:
            merged[key][CONF_LIGHTS] += gateway[CONF_LIGHTS]
        else:
            merged[key] = {**gateway, CONF_LIGHTS: list(gateway[CONF_LIGHTS])}
    return list(merged.values())


async def async_setup_entry(hass: HomeAssistant, entry: DaliConfigEntry) -> bool:
    """Connect to a gateway and set up its lamps."""
    _async_take_over_entities(hass, entry)
    client = ResiClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT),
    )
    gateway = ResiGateway(client)
    try:
        await client.connect()
        try:
            version = await gateway.version()
        except ResiConnectionError:
            raise
        except ResiError:
            version = None
    except ResiConnectionError as err:
        await client.close()
        raise ConfigEntryNotReady(str(err)) from err

    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer=MANUFACTURER,
        model=MODEL,
        sw_version=version,
    )

    lamps = {
        subentry.subentry_id: LampCoordinator(hass, entry, subentry, gateway)
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_LAMP
    }
    entry.runtime_data = RuntimeData(gateway, device.id, lamps)
    for coordinator in lamps.values():
        coordinator.async_start()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    async def first_refresh() -> None:
        # In the background: a bus can have 64 lamps, one request at a time.
        for coordinator in lamps.values():
            await coordinator.async_refresh()

    entry.async_create_background_task(hass, first_refresh(), f"{DOMAIN} first refresh")
    return True


@callback
def _async_take_over_entities(hass: HomeAssistant, entry: DaliConfigEntry) -> None:
    """Move here the entities that the lamps had under the previous domain.

    They keep entity_id, history and customisations.
    """
    registry = er.async_get(hass)
    for subentry in entry.subentries.values():
        if not subentry.unique_id:
            continue
        entity_id = registry.async_get_entity_id(
            Platform.LIGHT, LEGACY_DOMAIN, subentry.unique_id
        )
        if entity_id is None or registry.async_get_entity_id(
            Platform.LIGHT, DOMAIN, subentry.unique_id
        ):
            continue
        try:
            registry.async_update_entity_platform(
                entity_id,
                DOMAIN,
                new_config_entry_id=entry.entry_id,
                new_config_subentry_id=subentry.subentry_id,
                new_device_id=None,
            )
        except ValueError as err:
            # Going on would create a duplicate of every lamp.
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="legacy_running",
                translation_placeholders={"domain": LEGACY_DOMAIN},
            ) from err
        _LOGGER.info("Took over %s from %s", entity_id, LEGACY_DOMAIN)


async def _async_reload(hass: HomeAssistant, entry: DaliConfigEntry) -> None:
    """Reload after a change to the gateway or its lamps."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: DaliConfigEntry) -> bool:
    """Unload a gateway."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.gateway.client.close()
    return unloaded
