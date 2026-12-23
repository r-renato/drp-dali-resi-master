"""Config flow and import of the version 1 YAML."""

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.drp_light_dali_master.const import DOMAIN

from .fake_gateway import FakeGateway

LAMP_INPUT = {
    "name": "Studio",
    "address": 1,
    "color_mode": "color_temp",
    "min_kelvin": 2700,
    "max_kelvin": 6500,
    "scan_interval": 60,
}


def yaml(port: int, *lights: dict, name: str = "Casa") -> dict:
    return {
        "name": name,
        "host": "127.0.0.1",
        "port": port,
        "type": "tcp",
        "lights": list(lights),
    }


async def test_user_flow(hass: HomeAssistant, gateway: FakeGateway) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    port = gateway.port
    await gateway.stop()
    user_input = {"name": "Casa", "host": "127.0.0.1", "port": port}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["errors"] == {"base": "cannot_connect"}
    await gateway.start(port)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    again = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data=user_input
    )
    assert again["reason"] == "already_configured"


async def test_add_and_change_lamp(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway(())
    flows = hass.config_entries.subentries
    result = await flows.async_init(
        (entry.entry_id, "lamp"), context={"source": SOURCE_USER}
    )
    result = await flows.async_configure(
        result["flow_id"], {**LAMP_INPUT, "max_kelvin": 2000}
    )
    assert result["errors"] == {"max_kelvin": "invalid_kelvin_range"}
    result = await flows.async_configure(result["flow_id"], LAMP_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("light.studio").state == "on"

    result = await flows.async_init(
        (entry.entry_id, "lamp"), context={"source": SOURCE_USER}
    )
    result = await flows.async_configure(result["flow_id"], LAMP_INPUT)
    assert result["errors"] == {"address": "address_in_use"}

    subentry_id = next(iter(entry.subentries))
    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    result = await flows.async_configure(
        result["flow_id"], {**LAMP_INPUT, "address": 0}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("light.studio").attributes["lamp_address"] == 0
    assert len(er.async_get(hass).entities) == 1


async def test_reconfigure_gateway(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway()
    await gateway.stop()
    await gateway.start()
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "Nuovo", "host": "127.0.0.1", "port": gateway.port},
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (entry.title, entry.data["port"]) == ("Nuovo", gateway.port)
    assert hass.states.get("light.cct").state == "on"


async def test_yaml_import_keeps_entities(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    """Version 1 entities are the same ones after the upgrade."""
    registry = er.async_get(hass)
    for unique_id, name in (("luce_sala_0", "rinominata"), ("mio_id", "bagno")):
        registry.async_get_or_create(
            "light", DOMAIN, unique_id, suggested_object_id=name
        )
    MockConfigEntry(domain=DOMAIN, version=1, data={}).add_to_hass(hass)

    config = {
        DOMAIN: [
            yaml(
                gateway.port,
                {"name": "Luce Sala", "slave": 0, "color_mode": "brightness"},
                {"name": "Bagno", "slave": 1, "unique_id": "mio_id"},
            ),
            yaml(
                gateway.port,
                {"name": "Colore", "slave": 2, "color_mode": "hs"},
                name="Stesso gateway",
            ),
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert [entry.title for entry in entries] == ["Casa"]
    assert len(entries[0].subentries) == 3
    assert {e.entity_id: e.unique_id for e in registry.entities.values()} == {
        "light.rinominata": "luce_sala_0",
        "light.bagno": "mio_id",
        "light.colore": "colore_2",
    }
    assert hass.states.get("light.rinominata").name == "Luce Sala"
    assert hass.states.get("light.bagno").state == "on"
    assert hass.states.get("light.colore").attributes["color_mode"] == "brightness"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "yaml_imported")
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entries[0].entry_id)
    assert len(devices) == 4
    assert sum(device.via_device_id is not None for device in devices) == 3


async def test_yaml_is_imported_once(hass: HomeAssistant, gateway: FakeGateway) -> None:
    config = {DOMAIN: [yaml(gateway.port, {"name": "Luce", "slave": 0})]}
    existing = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=f"127.0.0.1:{gateway.port}",
        data={"host": "127.0.0.1", "port": gateway.port},
    )
    existing.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.config_entries.async_entries(DOMAIN) == [existing]
