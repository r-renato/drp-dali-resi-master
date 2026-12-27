"""Settings stored in the lamps, and the brightness inside their limits."""

from homeassistant.core import HomeAssistant
import pytest
import voluptuous as vol

from custom_components.drp_dali_resi_master.lamp_settings import SETTINGS_SCHEMA

from .conftest import FakeRelay, lamp, wait_for
from .fake_gateway import FakeGateway
from .test_light import call

SENSOR = "sensor.dali_lamps_different_from_yaml"
AS_READ = {
    "min_level": 50,
    "max_level": 190,
    "power_on_level": 0,
    "bus_failure_level": "keep",
    "fade_time": 1.0,
    "fade_rate": 45,
    "groups": [2],
}


def set_lamp(gateway: FakeGateway, address: int = 0) -> None:
    device = gateway.lamps[address]
    device.min_level, device.max_level = 50, 190
    device.power_on_level, device.bus_failure_level = 0, 255
    device.fade, device.groups = 0x27, 1 << 2


async def test_settings_are_read_as_in_the_yaml(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    set_lamp(gateway)
    await setup_gateway((lamp("Bri", 0, "brightness", dali=AS_READ),))
    attributes = hass.states.get("light.bri").attributes
    assert attributes["lamp_settings"] == AS_READ
    assert SETTINGS_SCHEMA(attributes["lamp_settings"]) == AS_READ
    assert attributes["lamp_settings_differences"] == {}
    sensor = hass.states.get(SENSOR)
    assert (sensor.state, sensor.attributes["not_read"]) == ("0", [])


async def test_differences(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    set_lamp(gateway)
    gateway.lamps[0].physical_min_level = 25
    wanted = {"min_level": 10, "power_on_level": "last", "max_level": 190}
    await setup_gateway(
        (lamp("Bri", 0, "brightness", dali=wanted), lamp("Cct", 1, "color_temp"))
    )
    expected = {
        "min_level": {"yaml": 10, "lamp": 50, "physical_min_level": 25},
        "power_on_level": {"yaml": "last", "lamp": 0},
    }
    sensor = hass.states.get(SENSOR)
    assert (sensor.state, sensor.attributes["lamps"]) == ("1", ["Bri"])
    assert sensor.attributes["differences"] == {"Bri": expected}
    light = hass.states.get("light.bri").attributes
    assert light["lamp_settings_differences"] == expected


async def test_nothing_is_written_without_a_request(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    await setup_gateway((lamp("Bri", 0, "brightness", dali=AS_READ),))
    assert hass.states.get(SENSOR).state == "1"
    assert {
        request.split(":")[0].split("=")[0]
        for request in gateway.requests
        if "LAMP" in request or "GROUP" in request or "CMD" in request
    } == {"#LAMP COMMAND ANSWER"}


async def test_unknown_without_power(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, relay: FakeRelay
) -> None:
    relay.addresses = [0]
    relay.start_delay = 0
    relay.set(False)
    set_lamp(gateway)
    zone = {
        "name": "Zone",
        "switch": relay.entity_id,
        "wall_switch_power": False,
        "groups": [],
        "lamps": [lamp("Bri", 0, "brightness", dali={**AS_READ, "min_level": 60})],
    }
    entry = await setup_gateway((), (zone,))
    # Until the lamp is read its limits are those of the YAML.
    coordinator = entry.runtime_data.lamps[0]
    assert (coordinator.to_level(1), coordinator.to_level(255)) == (60, 190)
    sensor = hass.states.get(SENSOR)
    assert (sensor.state, sensor.attributes["not_read"]) == ("0", ["Bri"])
    relay.set(True)
    await wait_for(lambda: hass.states.get(SENSOR).state == "1")
    assert hass.states.get(SENSOR).attributes["not_read"] == []
    assert coordinator.to_level(1) == 50


async def test_a_question_without_answer_is_not_asked_for_ever(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    gateway.lamps[0].bus_failure_level = None
    entry = await setup_gateway((lamp("Bri", 0, "brightness", dali=AS_READ),))
    for _ in range(5):
        await entry.runtime_data.lamps[0].async_refresh()
    asked = gateway.requests.count("#LAMP COMMAND ANSWER:0=0xA4")
    await entry.runtime_data.lamps[0].async_refresh()
    assert gateway.requests.count("#LAMP COMMAND ANSWER:0=0xA4") == asked
    assert hass.states.get("light.bri").state == "off"
    assert hass.states.get(SENSOR).attributes["not_read"] == ["Bri"]


@pytest.mark.parametrize(
    ("brightness", "level"), [(255, 190), (1, 50), (128, 120), (64, 84)]
)
async def test_brightness_covers_the_range_of_the_lamp(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, brightness, level
) -> None:
    set_lamp(gateway)
    await setup_gateway((lamp("Bri", 0, "brightness"),))
    await call(hass, "turn_on", "light.bri", brightness=brightness)
    assert gateway.lamps[0].level == level
    shown = hass.states.get("light.bri").attributes["brightness"]
    assert abs(shown - brightness) <= 1
    sent = len([r for r in gateway.requests if "ARC POWER" in r or "LEVEL" in r])
    await wait_for(lambda: gateway.requests[-1].endswith("0xA0"))
    # The lamp has what was asked: the command is not repeated.
    assert sent == len(
        [r for r in gateway.requests if "ARC POWER" in r or "LEVEL" in r]
    )


async def test_group_with_lamps_of_different_ranges(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    set_lamp(gateway)
    lamps = [lamp("Bri", 0, "brightness"), lamp("Rgb", 2, "rgb")]
    zone = {
        "name": "Zone",
        "unique_id": "zone",
        "wall_switch_power": False,
        "groups": [],
        "lamps": [*lamps, lamp("Relay", 4, "onoff")],
    }
    gateway.lamps[4].min_level = 50
    await setup_gateway((), (zone,))
    await call(hass, "turn_on", "light.zone_zone", brightness=128)
    assert [gateway.lamps[a].level for a in (0, 2, 4)] == [120, 127, 254]
    assert hass.states.get("light.zone_zone").attributes["brightness"] == 128


@pytest.mark.parametrize(
    "settings",
    [
        {"min_level": 0},
        {"min_level": 100, "max_level": 50},
        {"fade_time": 0.8},
        {"fade_rate": 50},
        {"power_on_level": 255},
        {"power_on_level": "keep"},
        {"groups": [16]},
        {"groups": [1, 1]},
        {"scenes": [1]},
    ],
)
def test_wrong_settings(settings: dict) -> None:
    with pytest.raises(vol.Invalid):
        SETTINGS_SCHEMA(settings)
