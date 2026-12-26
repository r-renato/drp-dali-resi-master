"""The YAML configuration and the upgrade from the previous versions."""

from pathlib import Path

from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentryData,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockEntity,
    MockEntityPlatform,
)
import voluptuous as vol

from custom_components.drp_dali_resi_master.config import GATEWAYS_SCHEMA
from custom_components.drp_dali_resi_master.const import DOMAIN, LEGACY_DOMAIN

from .conftest import wait_read
from .fake_gateway import FakeGateway

SWITCH = {"name": "Pulsante", "unique_id": "pulsante", "dali_group": 2}


def lamp(name: str, address: int, mode: str = "brightness", **extra: object) -> dict:
    return {
        "name": name,
        "unique_id": f"id_{address}",
        "address": address,
        "color_mode": mode,
        **extra,
    }


def new_yaml(port: int, **extra: object) -> dict:
    """Return a configuration in the current format."""
    return {
        "name": "DALI RESI Master",
        "version": "1.0.0",
        "host": "127.0.0.1",
        "port": port,
        "scan_interval": 60,
        "lamps": [lamp("Emergenza", 3, "rgbww")],
        "zones": [
            {
                "name": "Sala",
                "unique_id": "zona_sala",
                "switch": "switch.sala",
                "wall_switch_power": True,
                "lamps": [lamp("Luce Sala", 0), lamp("Bagno", 1, "color_temp")],
                "groups": [{"name": "Relax", "unique_id": "relax", "lamps": [0]}],
            }
        ],
        **extra,
    }


def old_yaml(port: int, *lights: dict, name: str = "Casa") -> dict:
    """Return a configuration in the format of the versions up to 3.0."""
    return {
        "name": name,
        "host": "127.0.0.1",
        "port": port,
        "type": "tcp",
        "lights": list(lights),
    }


async def start(hass: HomeAssistant, *gateways: dict) -> MockConfigEntry | None:
    """Start with a configuration; return the entry of the first gateway."""
    config = {DOMAIN: list(gateways)} if gateways else {}
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    await wait_read(hass, entry)
    return entry


def version_3_0(hass: HomeAssistant, port: int) -> MockConfigEntry:
    """Return an installation left by version 3.0, with a device for each lamp."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        title="Casa",
        unique_id=f"127.0.0.1:{port}",
        data={"host": "127.0.0.1", "port": port, "timeout": 0.3},
        subentries_data=[
            ConfigSubentryData(
                data={
                    "address": address,
                    "color_mode": "brightness",
                    "scan_interval": 60,
                    "min_kelvin": 1000,
                    "max_kelvin": 10000,
                    "switch_constraint": "switch.sala",
                },
                subentry_type="lamp",
                title=name,
                unique_id=f"id_{address}",
            )
            for address, name in ((0, "Luce Sala"), (1, "Bagno"), (2, "Tolta"))
        ],
    )
    entry.add_to_hass(hass)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="Casa",
    )
    for subentry in entry.subentries.values():
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=subentry.subentry_id,
            identifiers={(DOMAIN, subentry.unique_id)},
            name=subentry.title,
        )
        entities.async_get_or_create(
            "light",
            DOMAIN,
            subentry.unique_id,
            config_entry=entry,
            config_subentry_id=subentry.subentry_id,
            device_id=device.id,
            has_entity_name=True,
            original_name=None,
            suggested_object_id=f"mia_{subentry.unique_id}",
        )
    return entry


async def test_new_installation(hass: HomeAssistant, gateway: FakeGateway) -> None:
    hass.states.async_set("switch.sala", "on")
    entry = await start(hass, new_yaml(gateway.port))
    assert set(hass.states.async_entity_ids("light")) == {
        "light.emergenza",
        "light.luce_sala",
        "light.bagno",
        "light.zone_sala",
        "light.group_relax",
    }
    assert hass.states.get("light.zone_sala").name == "Zone Sala"
    assert hass.states.get("light.luce_sala").name == "Luce Sala"
    assert "power_supply" not in hass.states.get("light.emergenza").attributes
    assert hass.states.get("sensor.dali_resi_master_configuration_version")
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [(d.name, d.configuration_url) for d in devices] == [
        ("DALI RESI Master", "http://127.0.0.1")
    ]
    assert not ir.async_get(hass).issues


async def test_upgrade_from_version_3_0(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    """Lights keep entity_id and area; the devices of the lamps go away."""
    hass.states.async_set("switch.sala", "on")
    old = version_3_0(hass, gateway.port)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    area = ar.async_get(hass).async_create("Sala")
    device = devices.async_get(entities.async_get("light.mia_id_0").device_id)
    devices.async_update_device(device.id, area_id=area.id, name_by_user="La mia")

    entry = await start(hass, new_yaml(gateway.port))
    assert entry is old
    assert (entry.version, entry.title) == (2, "DALI RESI Master")
    assert not entry.subentries
    assert {
        e.entity_id: e.unique_id
        for e in entities.entities.values()
        if e.domain == "light"
    } == {
        "light.mia_id_0": "id_0",
        "light.mia_id_1": "id_1",
        "light.emergenza": "id_3",
        "light.zone_sala": "zona_sala",
        "light.group_relax": "relax",
    }
    assert entities.async_get("light.mia_id_0").area_id == area.id
    assert hass.states.get("light.mia_id_0").name == "La mia"
    assert hass.states.get("light.mia_id_1").name == "Bagno"
    assert hass.states.get("light.mia_id_1").state == "on"
    left = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert [d.name for d in left] == ["DALI RESI Master"]


async def test_upgrade_without_yaml(hass: HomeAssistant, gateway: FakeGateway) -> None:
    """Version 3.0 asked to remove the YAML: the lamps are still there."""
    hass.states.async_set("switch.sala", "on")
    version_3_0(hass, gateway.port)
    await start(hass)
    assert hass.states.get("light.mia_id_1").state == "on"
    assert hass.states.get("light.mia_id_1").attributes["power_supply"] == "on"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "yaml_missing")


async def test_yaml_is_read_at_every_start(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    """Also when the gateway has changed address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title="Vecchio",
        unique_id="192.0.2.1:502",
        data=GATEWAYS_SCHEMA([new_yaml(502, host="192.0.2.1")])[0],
    )
    entry.add_to_hass(hass)
    entities = er.async_get(hass)
    entities.async_get_or_create("light", DOMAIN, "tolta", config_entry=entry)
    config = new_yaml(gateway.port, version="1.0.1")
    config["zones"][0]["lamps"][0]["name"] = "Nuovo nome"
    config["zones"][0]["groups"] = []
    assert await start(hass, config) is entry
    assert entry.unique_id == f"127.0.0.1:{gateway.port}"
    assert entry.title == "DALI RESI Master"
    assert {e.unique_id for e in entities.entities.values() if e.domain == "light"} == {
        "id_0",
        "id_1",
        "id_3",
        "zona_sala",
    }
    version = hass.states.get("sensor.dali_resi_master_configuration_version")
    assert version.state == "1.0.1"


async def test_old_yaml_keeps_entities(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    """Version 1 entities are the same ones after the upgrade."""
    registry = er.async_get(hass)
    for unique_id, name in (("luce_sala_0", "rinominata"), ("mio_id", "bagno")):
        registry.async_get_or_create(
            "light", LEGACY_DOMAIN, unique_id, suggested_object_id=name
        )
    MockConfigEntry(domain=LEGACY_DOMAIN, data={}).add_to_hass(hass)
    hass.states.async_set("switch.sala", "off")
    entry = await start(
        hass,
        old_yaml(
            gateway.port,
            {
                "name": "Luce Sala",
                "slave": 0,
                "color_mode": "brightness",
                "switch_constraint": "switch.sala",
                "forced_device_type": 8,
            },
            {"name": "Bagno", "slave": 1, "unique_id": "mio_id"},
        ),
        old_yaml(
            gateway.port,
            {"name": "Colore", "slave": 2, "color_mode": "hs"},
            name="Stesso gateway",
        ),
    )
    assert entry.title == "Casa"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert not hass.config_entries.async_entries(LEGACY_DOMAIN)
    assert {e.platform for e in registry.entities.values()} == {DOMAIN}
    assert {
        e.entity_id: e.unique_id
        for e in registry.entities.values()
        if e.domain == "light"
    } == {
        "light.rinominata": "luce_sala_0",
        "light.bagno": "mio_id",
        "light.colore": "colore_2",
    }
    assert hass.states.get("light.rinominata").name == "Luce Sala"
    assert hass.states.get("light.rinominata").attributes["power_supply"] == "off"
    assert hass.states.get("light.bagno").state == "on"
    assert hass.states.get("light.colore").attributes["color_mode"] == "brightness"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "yaml_old_format")


async def test_nothing_is_configured_in_the_interface(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["reason"] == "yaml_only"


def _wrong(change) -> dict:
    config = new_yaml(502)
    change(config, config["zones"][0])
    return config


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c, z: z["groups"][0].update(lamps=[0, 3]), "not in zone Sala"),
        (lambda c, z: z["lamps"][1].update(address=0), "address 0 is used twice"),
        (lambda c, z: z.update(unique_id="id_3"), "id_3 is used twice"),
        (
            lambda c, z: c.update(wall_switches=[SWITCH, {**SWITCH, "unique_id": "b"}]),
            "DALI group 2 is used twice",
        ),
        (
            lambda c, z: c.update(wall_switches=[{**SWITCH, "unique_id": "relax"}]),
            "relax is used twice",
        ),
        (
            lambda c, z: c.update(wall_switches=[{**SWITCH, "dali_group": 16}]),
            "at most 15",
        ),
        (lambda c, z: z.pop("switch"), "needs a switch"),
        (lambda c, z: z["lamps"][0].update(color_mode="boh"), "color_mode"),
        (lambda c, z: z["lamps"][0].update(slave=0), "slave"),
        (lambda c, z: z["lamps"][0].update(address=64), "at most 63"),
        (
            lambda c, z: c["lamps"][0].update(min_kelvin=5000, max_kelvin=3000),
            "lower than",
        ),
    ],
)
def test_wrong_yaml(change, message: str) -> None:
    with pytest.raises(vol.Invalid) as error:
        GATEWAYS_SCHEMA([_wrong(change)])
    assert message in str(error.value)


def test_example_of_the_readme() -> None:
    """The example can be copied as it is."""
    from homeassistant.util.yaml import parse_yaml

    readme = (Path(__file__).parent.parent / "README.md").read_text("utf-8")
    example = readme.split("```yaml\n# Storico", 1)[1].split("```", 1)[0]
    config = parse_yaml("# Storico" + example)
    assert GATEWAYS_SCHEMA(config[DOMAIN])[0]["zones"]


async def test_legacy_integration_still_running(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    """No duplicates are created next to the lamps of the old integration."""
    platform = MockEntityPlatform(hass, domain="light", platform_name=LEGACY_DOMAIN)
    await platform.async_add_entities([MockEntity(unique_id="id_0", name="Vecchia")])
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: [new_yaml(gateway.port)]})
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(er.async_get(hass).entities) == 1
