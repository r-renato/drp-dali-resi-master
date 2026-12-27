"""DALI lamps behind a RESI DALI Ethernet gateway."""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Any

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_LIGHTS,
    CONF_NAME,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    CONF_UNIQUE_ID,
    Platform,
)
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.service import async_register_platform_entity_service
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
import voluptuous as vol

from .binary_sensor import bus_problem_id, gateway_connection_id, lamp_problem_id
from .bus_monitor import BusMonitor
from .button import apply_settings_id
from .config import GATEWAYS_SCHEMA, iter_lamps, iter_unique_ids
from .const import (
    CONF_ADDRESS,
    CONF_COLOR_MODE,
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
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DOMAIN,
    LEGACY_DOMAIN,
)
from .coordinator import (
    DaliConfigEntry,
    GatewayMetadata,
    LampCoordinator,
    LampGroup,
    RuntimeData,
)
from .event import lamp_event_id
from .health import GatewayHealth
from .light import async_apply_settings
from .power import PowerSupply
from .resi_client import ResiClient, ResiConnectionError, ResiError
from .resi_gateway import ResiGateway
from .sensor import configuration_version_id, lamps_to_set_id, lamps_with_problems_id

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.SENSOR,
]

STORAGE_VERSION = 1
STORAGE_DELAY = 10

CONFIG_SCHEMA = vol.Schema({DOMAIN: GATEWAYS_SCHEMA}, extra=vol.ALLOW_EXTRA)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Bring the config entries in line with the YAML."""
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "apply_settings",
        entity_domain=Platform.LIGHT,
        func=async_apply_settings,
        schema=None,
        supports_response=SupportsResponse.OPTIONAL,
    )
    for entry in hass.config_entries.async_entries(LEGACY_DOMAIN):
        # Version 1 could create an empty entry that did nothing.
        if CONF_HOST not in entry.data:
            _LOGGER.info("Removing the empty config entry left by version 1")
            await hass.config_entries.async_remove(entry.entry_id)

    entries = hass.config_entries.async_entries(DOMAIN)
    old_format = False
    for gateway in config.get(DOMAIN, []):
        old_format |= gateway.pop(CONF_LIGHTS, False)
        if entry := _find_entry(entries, gateway):
            entries.remove(entry)
            hass.config_entries.async_update_entry(
                entry,
                title=gateway[CONF_NAME],
                unique_id=f"{gateway[CONF_HOST]}:{gateway[CONF_PORT]}",
                data=gateway,
            )
        else:
            hass.async_create_task(
                hass.config_entries.flow.async_init(
                    DOMAIN, context={"source": SOURCE_IMPORT}, data=gateway
                )
            )
    # Left by version 3.0, which moved the configuration out of the YAML.
    ir.async_delete_issue(hass, DOMAIN, "yaml_imported")
    if old_format:
        _create_issue(hass, "yaml_old_format", {"domain": DOMAIN})
    for entry in entries:
        _create_issue(hass, "yaml_missing", {"domain": DOMAIN, "name": entry.title})
    return True


def _create_issue(hass: HomeAssistant, key: str, placeholders: dict[str, str]) -> None:
    ir.async_create_issue(
        hass,
        DOMAIN,
        key,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=key,
        translation_placeholders=placeholders,
    )


def _find_entry(
    entries: list[ConfigEntry], gateway: dict[str, Any]
) -> ConfigEntry | None:
    """Return the entry of a gateway, even if its address has changed."""
    unique_id = f"{gateway[CONF_HOST]}:{gateway[CONF_PORT]}"
    for entry in entries:
        if entry.unique_id == unique_id:
            return entry
    lamps = {lamp[CONF_UNIQUE_ID] for lamp in iter_lamps(gateway)}
    for entry in entries:
        known = {subentry.unique_id for subentry in entry.subentries.values()}
        if CONF_ZONES in entry.data:
            known.update(lamp[CONF_UNIQUE_ID] for lamp in iter_lamps(entry.data))
        if lamps & known:
            return entry
    return None


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Move the lamps of version 3.0 from subentries and devices to one device."""
    if entry.version > 2:
        return False
    if entry.version == 2:
        return True
    data = dict(entry.data)
    if CONF_ZONES not in data:
        # There is no YAML: go on with the lamps imported by version 3.0.
        data |= {
            CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
            CONF_ZONES: [],
            CONF_LAMPS: [
                {
                    CONF_NAME: subentry.title,
                    CONF_UNIQUE_ID: subentry.unique_id,
                    CONF_ADDRESS: subentry.data[CONF_ADDRESS],
                    CONF_COLOR_MODE: subentry.data[CONF_COLOR_MODE],
                    CONF_SCAN_INTERVAL: subentry.data.get(
                        CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                    ),
                    CONF_MIN_KELVIN: subentry.data.get(
                        CONF_MIN_KELVIN, DEFAULT_MIN_KELVIN
                    ),
                    CONF_MAX_KELVIN: subentry.data.get(
                        CONF_MAX_KELVIN, DEFAULT_MAX_KELVIN
                    ),
                }
                | (
                    {CONF_SWITCH: switch}
                    if (switch := subentry.data.get(CONF_SWITCH_CONSTRAINT))
                    else {}
                )
                for subentry in entry.subentries.values()
            ],
        }

    entities, devices = er.async_get(hass), dr.async_get(hass)
    gateway = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, entry.entry_id)}
    )
    names = {lamp[CONF_UNIQUE_ID]: lamp[CONF_NAME] for lamp in iter_lamps(data)}
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        # What was set on the device of the lamp goes to the light.
        changes: dict[str, Any] = {}
        if name := names.get(entity.unique_id):
            changes |= {"has_entity_name": False, "original_name": name}
        if entity.device_id and (device := devices.async_get(entity.device_id)):
            if device.area_id and not entity.area_id:
                changes["area_id"] = device.area_id
            if device.name_by_user and not entity.name:
                changes["name"] = device.name_by_user
        entities.async_update_entity(
            entity.entity_id,
            config_subentry_id=None,
            device_id=gateway.id,
            **changes,
        )
    for subentry_id in list(entry.subentries):
        hass.config_entries.async_remove_subentry(entry, subentry_id)
    hass.config_entries.async_update_entry(entry, data=data, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DaliConfigEntry) -> bool:
    """Connect to a gateway and set up its lamps."""
    _async_take_over_entities(hass, entry)
    client = ResiClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data.get("timeout", DEFAULT_TIMEOUT),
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

    metadata = GatewayMetadata(
        name=entry.title,
        configuration_url=f"http://{entry.data[CONF_HOST]}",
        firmware=version,
    )
    # The DALI groups tell which lamps a wall switch commands. They can only be
    # read when the lamps have power, so the last ones read are kept.
    store = _groups_store(hass, entry)
    dali_groups = await store.async_load() or {}

    async def save() -> None:
        await store.async_save(dali_groups)

    @callback
    def on_dali_groups(address: int, groups: int) -> None:
        if dali_groups.get(str(address)) != groups:
            dali_groups[str(address)] = groups
            store.async_delay_save(lambda: dali_groups, STORAGE_DELAY)

    lamps, groups, supplies = _build(hass, entry, gateway, dali_groups, on_dali_groups)
    health = GatewayHealth(hass, entry, gateway)
    bus = BusMonitor(hass, entry, gateway, lamps)
    entry.runtime_data = RuntimeData(
        gateway, metadata, lamps, groups, health, bus, save
    )
    for supply in supplies:
        entry.async_on_unload(supply.async_start())
    for lamp in lamps:
        lamp.async_start()

    _async_remove_old_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def first_refresh() -> None:
        # In the background: a bus can have 64 lamps, one request at a time.
        await health.async_refresh()
        for lamp in lamps:
            await lamp.async_refresh()

    entry.async_create_background_task(hass, first_refresh(), f"{DOMAIN} first refresh")
    entry.async_create_background_task(hass, bus.run(), f"{DOMAIN} bus monitor")
    return True


def _groups_store(hass: HomeAssistant, entry: ConfigEntry) -> Store[dict[str, int]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.dali_groups")


def _build(
    hass: HomeAssistant,
    entry: DaliConfigEntry,
    gateway: ResiGateway,
    dali_groups: dict[str, int],
    on_dali_groups: Callable[[int, int], None],
) -> tuple[list[LampCoordinator], list[LampGroup], list[PowerSupply]]:
    """Create lamps, zones and groups from the configuration."""
    supplies: dict[str, PowerSupply] = {}

    def supply(entity_id: str | None) -> PowerSupply | None:
        if entity_id is None:
            return None
        return supplies.setdefault(entity_id, PowerSupply(hass, entity_id))

    def lamp(config: dict[str, Any], **zone: Any) -> LampCoordinator:
        return LampCoordinator(
            hass,
            entry,
            gateway,
            config,
            dali_groups=dali_groups.get(str(config[CONF_ADDRESS])),
            on_dali_groups=on_dali_groups,
            **zone,
        )

    lamps = [
        lamp(config, supply=supply(config.get(CONF_SWITCH)))
        for config in entry.data[CONF_LAMPS]
    ]
    groups: list[LampGroup] = []
    for zone in entry.data[CONF_ZONES]:
        zone_supply = supply(zone.get(CONF_SWITCH))
        members = {
            config[CONF_ADDRESS]: lamp(
                config,
                supply=zone_supply,
                wall_switch_power=zone[CONF_WALL_SWITCH_POWER],
            )
            for config in zone[CONF_LAMPS]
        }
        lamps += members.values()
        if CONF_UNIQUE_ID in zone:
            groups.append(
                LampGroup(
                    f"Zone {zone[CONF_NAME]}",
                    zone[CONF_UNIQUE_ID],
                    tuple(members.values()),
                    zone_supply,
                )
            )
        groups += [
            LampGroup(
                f"Group {group[CONF_NAME]}",
                group[CONF_UNIQUE_ID],
                tuple(members[address] for address in group[CONF_LAMPS]),
                zone_supply,
            )
            for group in zone[CONF_GROUPS]
        ]
    return lamps, groups, list(supplies.values())


@callback
def _async_remove_old_entities(hass: HomeAssistant, entry: DaliConfigEntry) -> None:
    """Remove the entities that are no longer in the YAML.

    Home Assistant remembers their settings, in case they come back.
    """
    registry = er.async_get(hass)
    expected = {
        (Platform.LIGHT, unique_id) for unique_id in iter_unique_ids(entry.data)
    }
    if entry.data.get(CONF_VERSION):
        expected.add((Platform.SENSOR, configuration_version_id(entry)))
    expected |= {
        (Platform.SENSOR, lamps_with_problems_id(entry)),
        (Platform.SENSOR, lamps_to_set_id(entry)),
        (Platform.BUTTON, apply_settings_id(entry)),
        (Platform.BINARY_SENSOR, bus_problem_id(entry)),
        (Platform.BINARY_SENSOR, gateway_connection_id(entry)),
    }
    expected |= {
        (Platform.EVENT, switch[CONF_UNIQUE_ID])
        for switch in entry.data.get(CONF_WALL_SWITCHES, [])
    }
    for lamp in entry.runtime_data.lamps:
        expected.add((Platform.BINARY_SENSOR, lamp_problem_id(lamp.unique_id)))
        # Zero means that no wall switch commands the lamp.
        if lamp.dali_groups != 0:
            expected.add((Platform.EVENT, lamp_event_id(lamp.unique_id)))
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (entity.domain, entity.unique_id) not in expected:
            _LOGGER.info("Removing %s: it is not in the YAML", entity.entity_id)
            registry.async_remove(entity.entity_id)


@callback
def _async_take_over_entities(hass: HomeAssistant, entry: DaliConfigEntry) -> None:
    """Move here the entities that the lamps had under the previous domain.

    They keep entity_id, history and customisations.
    """
    registry = er.async_get(hass)
    for lamp in iter_lamps(entry.data):
        unique_id = lamp[CONF_UNIQUE_ID]
        entity_id = registry.async_get_entity_id(
            Platform.LIGHT, LEGACY_DOMAIN, unique_id
        )
        if entity_id is None or registry.async_get_entity_id(
            Platform.LIGHT, DOMAIN, unique_id
        ):
            continue
        try:
            registry.async_update_entity_platform(
                entity_id,
                DOMAIN,
                new_config_entry_id=entry.entry_id,
                new_config_subentry_id=None,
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


async def async_unload_entry(hass: HomeAssistant, entry: DaliConfigEntry) -> bool:
    """Unload a gateway."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.gateway.client.close()
        await entry.runtime_data.save()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget the DALI groups that were read."""
    await _groups_store(hass, entry).async_remove()
