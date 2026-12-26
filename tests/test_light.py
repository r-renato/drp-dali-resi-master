"""Behaviour of the lights."""

import asyncio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.drp_dali_resi_master import coordinator
from custom_components.drp_dali_resi_master.light import from_dali, to_dali

from .conftest import lamp, wait_for, wait_read
from .fake_gateway import FakeGateway


async def call(hass: HomeAssistant, service: str, entity: str, **data: object) -> None:
    await hass.services.async_call(
        "light", service, {"entity_id": entity, **data}, blocking=True
    )


async def refresh(hass: HomeAssistant, entry, address: int) -> None:
    for lamp_coordinator in entry.runtime_data.lamps:
        if lamp_coordinator.address == address:
            await lamp_coordinator.async_refresh()
    await hass.async_block_till_done()


def test_scaling() -> None:
    assert (to_dali(0), to_dali(1), to_dali(255)) == (0, 1, 254)
    assert (from_dali(0), from_dali(1), from_dali(254)) == (0, 1, 255)
    assert all(to_dali(from_dali(level)) == level for level in range(255))


async def test_initial_state(hass: HomeAssistant, setup_gateway) -> None:
    await setup_gateway()
    assert hass.states.get("light.bri").state == "off"
    assert hass.states.get("light.relay").state == "off"
    cct = hass.states.get("light.cct")
    assert (cct.state, cct.attributes["color_temp_kelvin"]) == ("on", 4000)
    assert hass.states.get("light.rgb").attributes["rgb_color"] == (10, 20, 30)
    rgbww = hass.states.get("light.rgbww").attributes
    assert rgbww["rgbww_color"] == (10, 20, 30, 40, 50)
    assert rgbww["lamp_device_type"] == "(8) Color lamp control gear"
    assert rgbww["lamp_control_gear"] is True
    assert rgbww["lamp_failure"] is False


async def test_turn_on_with_brightness_is_on_at_once(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    await setup_gateway()
    gateway.requests.clear()
    await call(hass, "turn_on", "light.bri", brightness=128)
    state = hass.states.get("light.bri")
    assert (state.state, state.attributes["brightness"]) == ("on", 128)
    assert gateway.requests == ["#LAMP ARC POWER:0=127"]


async def test_turn_on_and_off(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    await setup_gateway()
    gateway.lamps[0].max_level = 200
    await call(hass, "turn_on", "light.bri")
    assert hass.states.get("light.bri").attributes["brightness"] == from_dali(200)
    await call(hass, "turn_off", "light.bri")
    assert hass.states.get("light.bri").state == "off"
    assert gateway.lamps[0].level == 0
    await call(hass, "turn_on", "light.relay")
    assert hass.states.get("light.relay").state == "on"


async def test_turn_off_is_repeated_if_ignored(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    await setup_gateway()
    gateway.lamps[1].ignore_off = 1
    await call(hass, "turn_off", "light.cct")
    assert gateway.lamps[1].level == 0
    gateway.lamps[2].ignore_off = 2
    await call(hass, "turn_off", "light.rgb")
    assert hass.states.get("light.rgb").state == "on"


async def test_colour_keeps_level(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    await setup_gateway()
    await call(hass, "turn_on", "light.cct", color_temp_kelvin=3000)
    await call(hass, "turn_on", "light.rgb", rgb_color=[255, 0, 128])
    await call(hass, "turn_on", "light.rgbww", rgbww_color=[1, 2, 3, 4, 5])
    assert [gateway.lamps[i].level for i in (1, 2, 3)] == [100, 100, 100]
    assert gateway.lamps[1].mirek == 333
    assert "#LAMP RGBWAF:2,100,254,0,127,0,0" in gateway.requests
    assert gateway.lamps[3].channels[:5] == [1, 2, 3, 4, 5]
    assert hass.states.get("light.cct").attributes["color_temp_kelvin"] == 3000


async def test_colour_and_level_in_one_command(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    await setup_gateway()
    gateway.requests.clear()
    await call(hass, "turn_on", "light.cct", color_temp_kelvin=5000, brightness_pct=50)
    assert gateway.requests == ["#LAMP TC KELVIN:1,127,5000"]
    gateway.requests.clear()
    await call(hass, "turn_on", "light.rgbww", brightness=255)
    assert gateway.requests == ["#LAMP RGBWAF:3,254,10,20,30,40,50"]


async def test_changes_made_elsewhere_are_read(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway()
    gateway.lamps[1].mirek = 200
    gateway.lamps[1].level = 33
    gateway.lamps[2].channels[:3] = [1, 2, 3]
    gateway.lamps[2].failure = True
    await refresh(hass, entry, 1)
    await refresh(hass, entry, 2)
    cct = hass.states.get("light.cct").attributes
    assert (cct["color_temp_kelvin"], cct["brightness"]) == (5000, 33)
    rgb = hass.states.get("light.rgb").attributes
    assert (rgb["rgb_color"], rgb["lamp_failure"]) == ((1, 2, 3), True)


async def test_fade_shows_target(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway()
    await call(hass, "turn_on", "light.bri", brightness=200)
    gateway.lamps[0].fading, gateway.lamps[0].level = True, 20
    await refresh(hass, entry, 0)
    assert hass.states.get("light.bri").attributes["brightness"] == 200
    gateway.lamps[0].fading, gateway.lamps[0].level = False, 180
    await wait_for(
        lambda: hass.states.get("light.bri").attributes["brightness"] == from_dali(180)
    )


async def test_poll_in_progress_does_not_undo_command(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway, monkeypatch
) -> None:
    entry = await setup_gateway()
    lamp_coordinator = next(iter(entry.runtime_data.lamps))
    original = lamp_coordinator._async_read

    async def slow_read():
        state = await original()
        await call(hass, "turn_on", "light.bri", brightness=100)
        return state

    monkeypatch.setattr(lamp_coordinator, "_async_read", slow_read)
    await lamp_coordinator.async_refresh()
    assert hass.states.get("light.bri").state == "on"
    lamp_coordinator._async_cancel_verify()


async def test_missing_lamp(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway()
    gateway.lamps[1].present = False
    for expected in ("on", "on", "unavailable"):
        await refresh(hass, entry, 1)
        assert hass.states.get("light.cct").state == expected
    gateway.lamps[1].present = True
    await refresh(hass, entry, 1)
    assert hass.states.get("light.cct").state == "on"


async def test_gateway_outage(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway()
    port = gateway.port
    await gateway.stop()
    with pytest.raises(HomeAssistantError):
        await call(hass, "turn_on", "light.bri")
    await refresh(hass, entry, 0)
    assert hass.states.get("light.bri").state == "unavailable"
    await gateway.start(port)
    await asyncio.sleep(0.15)
    await refresh(hass, entry, 0)
    assert hass.states.get("light.bri").state == "off"
    await call(hass, "turn_on", "light.bri", brightness=10)
    assert gateway.lamps[0].level == 10


async def test_constraint_already_on_at_startup(
    hass: HomeAssistant, setup_gateway
) -> None:
    hass.states.async_set("switch.power", "on")
    await setup_gateway((lamp("Con", 1, "brightness", switch="switch.power"),))
    assert hass.states.get("light.con").state == "on"


async def test_constraint(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    hass.states.async_set("switch.power", "off")
    entry = await setup_gateway((lamp("Con", 1, "brightness", switch="switch.power"),))
    con = hass.states.get("light.con")
    assert (con.state, con.attributes["power_supply"]) == ("off", "off")
    assert con.attributes["power_supply_entity"] == "switch.power"
    assert not [r for r in gateway.requests if "LAMP" in r]
    hass.states.async_set("switch.power", "on")
    await wait_for(lambda: hass.states.get("light.con").state == "on")
    hass.states.async_set("switch.power", "off")
    await hass.async_block_till_done()
    assert hass.states.get("light.con").state == "off"
    gateway.requests.clear()
    await refresh(hass, entry, 1)
    await call(hass, "turn_off", "light.con")
    assert not gateway.requests
    hass.states.async_set("switch.power", "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get("light.con").state == "unavailable"


async def test_unreachable_gateway_is_retried_and_unload(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway()
    assert await hass.config_entries.async_unload(entry.entry_id)
    port = gateway.port
    await gateway.stop()
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await gateway.start(port)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    await wait_read(hass, entry)


async def test_rejected_requests_are_repeated(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    """The real gateway answers ERR now and then to valid requests."""
    entry = await setup_gateway()
    gateway.reject_next = 3
    await refresh(hass, entry, 1)
    assert hass.states.get("light.cct").attributes["lamp_errors"] == 0
    gateway.reject_next = 2
    await call(hass, "turn_on", "light.bri", brightness=255)
    assert gateway.lamps[0].level == 254


async def test_lamp_recovers_soon_after_a_failed_read(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway, monkeypatch
) -> None:
    """A lamp does not wait for its polling interval, one hour here."""
    entry = await setup_gateway()
    monkeypatch.setattr(coordinator, "MISS_RETRY_DELAY", 0.05)
    monkeypatch.setattr(coordinator, "UNAVAILABLE_RETRY_DELAY", 0.1)
    gateway.reject_next = 4
    await refresh(hass, entry, 1)
    assert hass.states.get("light.cct").state == "on"
    gateway.lamps[1].present = False
    await wait_for(lambda: hass.states.get("light.cct").state == "unavailable")
    gateway.lamps[1].present = True
    await wait_for(lambda: hass.states.get("light.cct").state == "on")


async def test_single_missing_answer_is_not_a_miss(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    entry = await setup_gateway()
    gateway.no_answer_next = 1
    await refresh(hass, entry, 1)
    assert hass.states.get("light.cct").attributes["lamp_errors"] == 0


async def test_power_on_with_rejected_requests(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(coordinator, "MISS_RETRY_DELAY", 0.05)
    hass.states.async_set("switch.power", "off")
    await setup_gateway((lamp("Con", 1, "brightness", switch="switch.power"),))
    gateway.reject_next = 6
    hass.states.async_set("switch.power", "on")
    await wait_for(lambda: hass.states.get("light.con").state == "on")
    assert "Error fetching" not in caplog.text


@pytest.mark.parametrize("data", [{}, {"brightness": 255}])
async def test_command_waits_for_a_lamp_that_is_starting(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway, data: dict
) -> None:
    """An automation powers the lamp and turns it on straight away."""
    hass.states.async_set("switch.power", "on")
    await setup_gateway((lamp("Con", 0, "brightness", switch="switch.power"),))
    hass.states.async_set("switch.power", "off")
    await hass.async_block_till_done()
    gateway.lamps[0].present = False
    hass.states.async_set("switch.power", "on")
    hass.loop.call_later(0.5, setattr, gateway.lamps[0], "present", True)
    await call(hass, "turn_on", "light.con", **data)
    assert gateway.lamps[0].level == 254
    assert hass.states.get("light.con").state == "on"


async def test_commands_keep_their_order_while_starting(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    hass.states.async_set("switch.power", "on")
    await setup_gateway((lamp("Con", 0, "brightness", switch="switch.power"),))
    hass.states.async_set("switch.power", "off")
    await hass.async_block_till_done()
    gateway.lamps[0].present = False
    hass.states.async_set("switch.power", "on")
    hass.loop.call_later(0.3, setattr, gateway.lamps[0], "present", True)
    await asyncio.gather(
        call(hass, "turn_on", "light.con"), call(hass, "turn_off", "light.con")
    )
    assert gateway.lamps[0].level == 0
    assert hass.states.get("light.con").state == "off"


async def test_lamp_that_does_not_turn_on_is_not_shown_as_on(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway, caplog
) -> None:
    await setup_gateway()
    gateway.lamps[0].present = False
    await call(hass, "turn_on", "light.bri")
    assert hass.states.get("light.bri").state == "off"
    assert "did not turn on" in caplog.text


async def test_partly_applied_command_is_repeated(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    """Seen on a real lamp: the colour was applied but the level was not."""
    await setup_gateway()
    gateway.lose_level = 1
    await call(hass, "turn_on", "light.rgb", rgb_color=[200, 30, 30], brightness=220)
    assert gateway.lamps[2].level == 100
    await wait_for(lambda: gateway.lamps[2].level == 219)
    await asyncio.sleep(0.2)
    assert hass.states.get("light.rgb").attributes["brightness"] == 220
    assert len([r for r in gateway.requests if r.startswith("#LAMP RGBWAF:")]) == 2


async def test_command_is_repeated_only_once(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway
) -> None:
    await setup_gateway()
    gateway.lose_level = 9
    await call(hass, "turn_on", "light.rgb", rgb_color=[200, 30, 30], brightness=220)
    await wait_for(lambda: hass.states.get("light.rgb").attributes["brightness"] == 100)
    await asyncio.sleep(0.2)
    assert len([r for r in gateway.requests if r.startswith("#LAMP RGBWAF:")]) == 2


@pytest.mark.parametrize("kelvin", [2703, 4321, 6499])
async def test_confirmed_command_is_not_repeated(
    hass: HomeAssistant, setup_gateway, gateway: FakeGateway, kelvin: int
) -> None:
    await setup_gateway()
    await call(hass, "turn_on", "light.cct", color_temp_kelvin=kelvin)
    await asyncio.sleep(0.2)
    assert len([r for r in gateway.requests if "TC KELVIN" in r]) == 1
