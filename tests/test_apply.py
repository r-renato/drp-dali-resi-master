"""Writing the settings of the YAML in the lamps."""

import asyncio

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.drp_dali_resi_master import resi_client
from custom_components.drp_dali_resi_master.const import DOMAIN

from .conftest import FakeRelay, lamp, wait_for
from .fake_gateway import FakeGateway
from .test_light import call
from .test_settings import AS_READ, SENSOR

BUTTON = "button.dali_apply_yaml_settings"
WANTED = {**AS_READ, "power_on_level": "last"}


def written(gateway: FakeGateway) -> list[str]:
    return [r for r in gateway.requests if "REPEAT" in r or "CMD16" in r]


def stored(gateway: FakeGateway, address: int = 0) -> tuple:
    device = gateway.lamps[address]
    return (
        device.min_level,
        device.max_level,
        device.power_on_level,
        device.bus_failure_level,
        device.fade,
    )


async def press(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": BUTTON}, blocking=True
    )


async def apply(hass: HomeAssistant, entity_id: str) -> dict:
    response = await hass.services.async_call(
        DOMAIN,
        "apply_settings",
        {"entity_id": entity_id},
        blocking=True,
        return_response=True,
    )
    return response[entity_id]


async def test_button(hass: HomeAssistant, gateway: FakeGateway, setup_gateway) -> None:
    gateway.lamps[0].groups = 1 << 5
    await setup_gateway(
        (lamp("Bri", 0, "brightness", dali=WANTED), lamp("B", 1, "rgb"))
    )
    others = [stored(gateway, address) for address in (1, 2, 3, 4)]
    await press(hass)
    assert stored(gateway) == (50, 190, 255, 255, 0x27)
    assert others == [stored(gateway, address) for address in (1, 2, 3, 4)]
    # The groups are not touched, and what is different is still shown.
    assert gateway.lamps[0].groups == 1 << 5
    assert hass.states.get(SENSOR).attributes["differences"] == {
        "Bri": {"groups": {"yaml": [2], "lamp": [5]}}
    }
    # The second time there is nothing to do.
    done = written(gateway)
    await press(hass)
    assert written(gateway) == done


async def test_one_lamp(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    """A lamp that is not dimmable, lit at half by a long touch."""
    gateway.lamps[4].min_level = gateway.lamps[4].level = 50
    wanted = {"min_level": 254, "max_level": 254}
    await setup_gateway(
        (lamp("Relay", 4, "onoff", dali=wanted), lamp("Bri", 0, "onoff", dali=wanted))
    )
    assert await apply(hass, "light.relay") == {
        "Relay": {
            "result": "done",
            "written": {"min_level": {"before": 50, "now": 254}},
            "still_different": {},
        }
    }
    assert written(gateway) == [
        "#DALI CMD16:0xA3FE",
        "#LAMP COMMAND REPEAT:4=0x2B",
    ]
    assert gateway.lamps[0].min_level == 1
    # A long touch no longer leaves it at half, and it still goes off.
    await call(hass, "turn_off", "light.relay")
    assert gateway.lamps[4].level == 0
    await call(hass, "turn_on", "light.relay")
    assert gateway.lamps[4].level == 254
    assert hass.states.get("light.relay").state == "on"


@pytest.mark.parametrize(
    "missed",
    [
        ["CMD16"],
        ["REPEAT"],
        ["=0x98"],
        ["=0xA2"],
        ["=0xA2", "=0xA2", "=0xA2"],
        ["CMD16", "REPEAT"],
    ],
)
async def test_missed_messages(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, missed: list[str]
) -> None:
    """Whatever is missed, no other value is ever stored."""
    gateway.lamps[0].dtr = 77
    await setup_gateway((lamp("Bri", 0, "brightness", dali={"min_level": 60}),))
    seen = set()
    store = gateway._lamp_command_repeat

    def spy(address, device, values):
        reply = store(address, device, values)
        seen.add(device.min_level)
        return reply

    gateway._lamp_command_repeat = spy
    gateway.missed = missed
    result = (await apply(hass, "light.bri"))["Bri"]
    assert result["written"] == {"min_level": {"before": 1, "now": 60}}
    assert (result["result"], seen, gateway.missed) == ("done", {60}, [])


async def test_limits_that_depend_on_each_other(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    gateway.lamps[0].min_level = 100
    gateway.lamps[1].max_level = 50
    await setup_gateway(
        (
            lamp("Low", 0, "brightness", dali={"min_level": 10, "max_level": 50}),
            lamp("High", 1, "brightness", dali={"min_level": 90, "max_level": 200}),
        )
    )
    await press(hass)
    assert stored(gateway, 0)[:2] == (10, 50)
    assert stored(gateway, 1)[:2] == (90, 200)
    assert hass.states.get(SENSOR).state == "0"


async def test_what_cannot_be_written(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    gateway.lamps[0].physical_min_level = gateway.lamps[0].min_level = 25
    gateway.lamps[1].deaf = True
    wanted = {"min_level": 10, "power_on_level": 0}
    await setup_gateway(
        (
            lamp("Bri", 0, "brightness", dali=wanted),
            lamp("Deaf", 1, "brightness", dali={"power_on_level": 0}),
            lamp("Good", 2, "brightness", dali={"power_on_level": 0}),
        )
    )
    with pytest.raises(HomeAssistantError) as error:
        await press(hass)
    assert error.value.translation_placeholders == {
        "no_power": "-",
        "no_answer": "-",
        "incomplete": "Bri, Deaf",
    }
    assert [gateway.lamps[a].power_on_level for a in (0, 1, 2)] == [0, 254, 0]
    assert gateway.lamps[0].min_level == 25


async def test_no_power_and_no_answer(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, relay: FakeRelay
) -> None:
    relay.addresses = [0]
    relay.set(False)
    zone = {
        "name": "Zone",
        "unique_id": "zone",
        "switch": relay.entity_id,
        "wall_switch_power": False,
        "groups": [],
        "lamps": [lamp("Dark", 0, "brightness", dali={"min_level": 60})],
    }
    await setup_gateway((lamp("Dead", 1, "rgb", dali={"min_level": 60}),), (zone,))
    gateway.lamps[1].present = False
    with pytest.raises(HomeAssistantError) as error:
        await press(hass)
    assert error.value.translation_placeholders == {
        "no_power": "Dark",
        "no_answer": "Dead",
        "incomplete": "-",
    }
    assert written(gateway) == []
    # The relay is not switched on for this.
    assert hass.states.get(relay.entity_id).state == "off"
    assert await apply(hass, "light.zone_zone") == {"Dark": {"result": "no_power"}}
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "apply_settings", {"entity_id": "light.zone_zone"}, blocking=True
        )


async def test_nothing_comes_between_the_messages(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    """The colour commands use the DTR too."""
    gateway.delay = 0.005
    entry = await setup_gateway(
        (lamp("Bri", 0, "brightness", dali=WANTED), lamp("Rgb", 2, "rgb"))
    )
    gateway.requests.clear()
    busy = True

    async def colours() -> None:
        while busy:
            await call(hass, "turn_on", "light.rgb", rgb_color=(255, 0, 0))
            await entry.runtime_data.lamps[1].async_refresh()

    task = asyncio.create_task(colours())
    await press(hass)
    busy = False
    await task
    assert any("RGBWAF" in request for request in gateway.requests)
    starts = [i for i, r in enumerate(gateway.requests) if "CMD16" in r]
    assert len(starts) == 5
    for start in starts:
        check, store, read = gateway.requests[start + 1 : start + 4]
        assert check == "#LAMP COMMAND ANSWER:0=0x98"
        assert store.startswith("#LAMP COMMAND REPEAT:0=0x2")
        assert read.startswith("#LAMP COMMAND ANSWER:0=0xA")


async def test_it_waits_for_the_wall_switches(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(resi_client, "QUIET_TIME", 0.4)
    entry = await setup_gateway((lamp("Bri", 0, "brightness", dali=WANTED),))
    entry.runtime_data.gateway.client.hold_polling()
    task = asyncio.create_task(press(hass))
    await asyncio.sleep(0.2)
    assert written(gateway) == []
    await task
    assert len(written(gateway)) == 10


async def test_gateway_lost(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    await setup_gateway((lamp("Bri", 0, "brightness", dali=WANTED),))
    gateway.silent = True
    with pytest.raises(HomeAssistantError) as error:
        await press(hass)
    assert error.value.translation_key == "command_failed"
    gateway.silent = False
    await wait_for(lambda: hass.states.get(BUTTON) is not None)


@pytest.mark.parametrize("missed", [[], ["=0xA0"], ["LAMP OFF"]])
async def test_a_lamp_that_is_off_stays_off(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, missed: list[str]
) -> None:
    """Some control gear light up at their new minimum."""
    gateway.lamps[4].lit_by_minimum = True
    wanted = {"min_level": 254, "power_on_level": 0}
    entry = await setup_gateway((lamp("Relay", 4, "onoff", dali=wanted),))
    gateway.missed = missed
    result = (await apply(hass, "light.relay"))["Relay"]
    assert (result["result"], gateway.missed) == ("done", [])
    assert (gateway.lamps[4].level, gateway.lamps[4].min_level) == (0, 254)
    await entry.runtime_data.lamps[0].async_refresh()
    assert hass.states.get("light.relay").state == "off"


async def test_a_lit_lamp_stays_lit(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    gateway.lamps[4].lit_by_minimum = True
    gateway.lamps[4].level = 254
    await setup_gateway((lamp("Relay", 4, "onoff", dali={"min_level": 254}),))
    await apply(hass, "light.relay")
    assert gateway.lamps[4].level == 254
    assert not any("OFF" in request for request in gateway.requests)


async def test_a_lamp_switched_on_meanwhile_stays_lit(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    """The touch of a wall switch comes together with the writing."""
    gateway.lamps[4].groups = 1 << 3
    await setup_gateway((lamp("Relay", 4, "onoff", dali={"min_level": 254}),))
    store = gateway._lamp_command_repeat

    def touched(address, device, values):
        reply = store(address, device, values)
        gateway.wall_switch(3, 254)
        return reply

    gateway._lamp_command_repeat = touched
    result = (await apply(hass, "light.relay"))["Relay"]
    assert (result["result"], gateway.lamps[4].level) == ("done", 254)
    assert not any("OFF" in request for request in gateway.requests)


@pytest.fixture
async def dark_zone(hass, gateway: FakeGateway, relay: FakeRelay, setup_gateway):
    """A room without power whose lamp lights up, dim, when it gets it."""
    device = gateway.lamps[0]
    device.min_level, device.power_on_level, device.groups = 50, 0, 1 << 3
    device.lit_by_power = True
    relay.addresses = [0]
    relay.start_delay = 0
    relay.set(False)

    async def setup(power_on_level: int):
        zone = {
            "name": "Zone",
            "switch": relay.entity_id,
            "wall_switch_power": False,
            "groups": [],
            "lamps": [
                lamp("Foyer", 0, "brightness", dali={"power_on_level": power_on_level})
            ],
        }
        return await setup_gateway((), (zone,))

    return setup


def offs(gateway: FakeGateway) -> int:
    return sum("OFF" in request for request in gateway.requests)


async def test_power_without_light(
    hass: HomeAssistant, gateway: FakeGateway, dark_zone, relay: FakeRelay
) -> None:
    await dark_zone(0)
    for times in (1, 2):
        relay.set(True)
        await wait_for(lambda: offs(gateway) == times)  # noqa: B023
        await asyncio.sleep(0.3)
        assert (gateway.lamps[0].level, offs(gateway)) == (0, times)
        assert hass.states.get("light.foyer").state == "off"
        assert hass.states.get(relay.entity_id).state == "on"
        relay.set(False)


async def test_power_with_light(
    gateway: FakeGateway, dark_zone, relay: FakeRelay
) -> None:
    """Only a zero in the YAML asks for it."""
    await dark_zone(50)
    relay.set(True)
    await asyncio.sleep(0.5)
    assert (gateway.lamps[0].level, offs(gateway)) == (50, 0)


async def test_light_asked_with_the_power(
    hass: HomeAssistant, gateway: FakeGateway, dark_zone, relay: FakeRelay
) -> None:
    await dark_zone(0)
    relay.set(True)
    await call(hass, "turn_on", "light.foyer", brightness=255)
    await asyncio.sleep(0.5)
    assert (gateway.lamps[0].level, offs(gateway)) == (254, 0)


async def test_wall_switch_touched_with_the_power(
    hass: HomeAssistant, gateway: FakeGateway, dark_zone, relay: FakeRelay
) -> None:
    await dark_zone(0)
    gateway.lamps[0].lit_by_power = False
    gateway.lamps[0].power_on_level = 0
    relay.set(True)
    await asyncio.sleep(0.02)
    gateway.wall_switch(3, 254)
    await asyncio.sleep(0.5)
    assert (gateway.lamps[0].level, offs(gateway)) == (254, 0)
    assert hass.states.get("light.foyer").state == "on"
