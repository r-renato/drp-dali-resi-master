"""Wall switches as events, and faults of lamps, bus and gateway."""

import asyncio

from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.drp_dali_resi_master import bus_monitor, coordinator, health

from .conftest import FakeRelay, lamp, wait_for
from .fake_gateway import FakeGateway

SWITCHES = (
    {"name": "Kitchen wall switch", "unique_id": "sw2", "dali_group": 2},
    {"name": "Bedroom wall switch", "unique_id": "sw4", "dali_group": 4},
)
KITCHEN = "event.kitchen_wall_switch"
BEDROOM = "event.bedroom_wall_switch"
PROBLEM = "binary_sensor.bri_problem"
SUMMARY = "sensor.dali_lamps_with_problems"
BUS = "binary_sensor.dali_bus_problem"
CONNECTION = "binary_sensor.dali_gateway_connection"


def state(hass: HomeAssistant, entity: str) -> str:
    return hass.states.get(entity).state


async def refresh(entry, address: int = 0) -> None:
    await next(
        lamp for lamp in entry.runtime_data.lamps if lamp.address == address
    ).async_refresh()


async def listening(gateway: FakeGateway) -> None:
    """Wait until the messages of the past have been read."""
    await wait_for(lambda: not gateway.ring)
    await asyncio.sleep(0.1)


async def test_events(hass: HomeAssistant, gateway: FakeGateway, setup_gateway) -> None:
    gateway.lamps[0].groups = 1 << 2
    gateway.lamps[1].groups = 1 << 2 | 1 << 4
    gateway.wall_switch(2, 254)  # Before the start: it is not a touch.
    await setup_gateway(wall_switches=SWITCHES)
    await listening(gateway)
    assert sorted(hass.states.async_entity_ids("event")) == [
        BEDROOM,
        "event.bri_wall_switch",
        "event.cct_wall_switch",
        KITCHEN,
    ]
    assert hass.states.get(KITCHEN).name == "Kitchen wall switch"
    assert state(hass, KITCHEN) == "unknown"
    gateway.requests.clear()

    gateway.wall_switch(2, 254)
    await wait_for(lambda: state(hass, KITCHEN) != "unknown")
    kitchen = hass.states.get(KITCHEN)
    assert kitchen.attributes["event_type"] == "pressed"
    assert (kitchen.attributes["command"], kitchen.attributes["dali_group"]) == (
        "on",
        2,
    )
    assert state(hass, "event.bri_wall_switch") != "unknown"
    assert state(hass, "event.cct_wall_switch") != "unknown"
    assert state(hass, BEDROOM) == "unknown"

    touched = state(hass, "event.bri_wall_switch")
    gateway.wall_switch(4, 0)
    await wait_for(lambda: state(hass, BEDROOM) != "unknown")
    assert hass.states.get(BEDROOM).attributes["command"] == "off"
    assert hass.states.get("event.cct_wall_switch").attributes["dali_group"] == 4
    assert state(hass, "event.bri_wall_switch") == touched
    # Commands sent from here are not touches.
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.bri"}, blocking=True
    )
    await listening(gateway)
    assert state(hass, "event.bri_wall_switch") == touched
    assert not any("GROUP" in request for request in gateway.requests)


async def test_repeated_message_is_one_touch(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(bus_monitor, "REPEAT_TIME", 0.3)
    await setup_gateway(wall_switches=SWITCHES)
    await listening(gateway)
    touches = []

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        if event.data["entity_id"] == KITCHEN:
            touches.append(event.data["new_state"].attributes.get("command"))

    # As a callback: otherwise it runs in a thread and the order can change.
    stop = hass.bus.async_listen("state_changed", changed)
    for _ in range(3):
        gateway.wall_switch(2, 1, command=True)
    await wait_for(lambda: touches)
    await listening(gateway)
    assert touches == [None]
    # On and off are two touches, even if they are read together.
    gateway.wall_switch(2, 254)
    gateway.wall_switch(2, 0)
    await wait_for(lambda: len(touches) == 3)
    assert touches[1:] == ["on", "off"]
    await asyncio.sleep(0.35)
    gateway.wall_switch(2, 0)
    await wait_for(lambda: len(touches) == 4)
    stop()


async def test_event_without_power(
    hass: HomeAssistant,
    gateway: FakeGateway,
    relay: FakeRelay,
    setup_gateway,
    monkeypatch,
) -> None:
    """The groups of a lamp are known after it had power, then for good."""
    monkeypatch.setattr(coordinator, "MISS_RETRY_DELAY", 0.05)
    monkeypatch.setattr(coordinator, "UNAVAILABLE_RETRY_DELAY", 0.05)
    relay.addresses = [0]
    gateway.lamps[0].groups = 1 << 2
    relay.set(False)
    zone = {
        "name": "Z",
        "switch": relay.entity_id,
        "wall_switch_power": False,
        "lamps": [lamp("Bri", 0, "brightness")],
        "groups": [],
    }
    entry = await setup_gateway((), (zone,), SWITCHES)
    event = "event.bri_wall_switch"
    assert hass.states.get(event) is None
    relay.set(True)
    await wait_for(lambda: hass.states.get(event) is not None)
    relay.set(False)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert state(hass, event) == "unknown"
    await listening(gateway)
    gateway.wall_switch(2, 254)
    await wait_for(lambda: state(hass, event) != "unknown")
    assert relay.calls == 0


async def test_removed_from_yaml(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    gateway.lamps[0].groups = 1 << 2
    entry = await setup_gateway(wall_switches=SWITCHES)
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            "lamps": entry.data["lamps"][1:],
            "wall_switches": [SWITCHES[0]],
        },
    )
    await hass.config_entries.async_reload(entry.entry_id)
    registry = er.async_get(hass)
    assert registry.async_get(KITCHEN)
    for entity in (BEDROOM, "event.bri_wall_switch", PROBLEM, "light.bri"):
        assert registry.async_get(entity) is None


async def test_silent_lamp(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, monkeypatch
) -> None:
    entry = await setup_gateway()
    assert state(hass, PROBLEM) == "off"
    assert hass.states.get(PROBLEM).attributes["reasons"] == []
    assert state(hass, SUMMARY) == "0"
    gateway.lamps[0].present = False
    for _ in range(4):
        await refresh(entry)
    # Not for some missed answers: it takes a while.
    assert (state(hass, PROBLEM), state(hass, "light.bri")) == ("off", "unavailable")
    monkeypatch.setattr(coordinator, "NO_ANSWER_TIME", 0)
    await refresh(entry)
    assert state(hass, PROBLEM) == "on"
    assert hass.states.get(PROBLEM).attributes["reasons"] == ["no_answer"]
    summary = hass.states.get(SUMMARY)
    assert (summary.state, summary.attributes["lamps"]) == ("1", ["Bri"])
    assert summary.attributes["reasons"] == {"Bri": ["no_answer"]}
    gateway.lamps[0].present = True
    await refresh(entry)
    assert (state(hass, PROBLEM), state(hass, SUMMARY)) == ("off", "0")


async def test_lamp_without_power_is_not_a_problem(
    hass: HomeAssistant,
    gateway: FakeGateway,
    relay: FakeRelay,
    setup_gateway,
    monkeypatch,
) -> None:
    monkeypatch.setattr(coordinator, "NO_ANSWER_TIME", 0)
    monkeypatch.setattr(coordinator, "MISS_RETRY_DELAY", 0.05)
    monkeypatch.setattr(coordinator, "UNAVAILABLE_RETRY_DELAY", 0.05)
    relay.addresses = [0]
    relay.set(False)
    entry = await setup_gateway((lamp("Bri", 0, "brightness", switch="switch.relay"),))
    await refresh(entry)
    assert (state(hass, PROBLEM), state(hass, SUMMARY)) == ("unknown", "0")
    relay.dead = [0]
    relay.set(True)
    await wait_for(lambda: state(hass, PROBLEM) == "on")
    # Without power nobody can tell if it has been repaired.
    relay.set(False)
    await refresh(entry)
    assert state(hass, PROBLEM) == "on"
    relay.dead = []
    relay.set(True)
    await wait_for(lambda: state(hass, PROBLEM) == "off")


@pytest.mark.parametrize("fault", ["failure", "gear_failure"])
async def test_reported_failure(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, monkeypatch, fault: str
) -> None:
    gateway.lamps[0].level = 254
    entry = await setup_gateway()
    setattr(gateway.lamps[0], fault, True)
    # Not at once: some lamps report it for a moment while they switch on.
    await refresh(entry)
    await refresh(entry)
    assert state(hass, PROBLEM) == "off"
    monkeypatch.setattr(coordinator, "FAILURE_TIME", 0)
    await refresh(entry)
    reason = {"failure": "lamp_failure"}.get(fault, fault)
    assert hass.states.get(PROBLEM).attributes["reasons"] == [reason]
    # Off, it cannot be checked.
    setattr(gateway.lamps[0], fault, False)
    gateway.lamps[0].level = 0
    await refresh(entry)
    assert hass.states.get(PROBLEM).attributes["reasons"] == [reason]
    gateway.lamps[0].level = 254
    await refresh(entry)
    assert state(hass, PROBLEM) == "off"


async def test_failures_reported_by_a_lamp_that_is_off(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, monkeypatch
) -> None:
    """Seen on real lamps: both bits are set whenever they are off."""
    monkeypatch.setattr(coordinator, "FAILURE_TIME", 0)
    gateway.lamps[0].failure = gateway.lamps[0].gear_failure = True
    entry = await setup_gateway()
    for _ in range(3):
        await refresh(entry)
    assert (state(hass, PROBLEM), state(hass, SUMMARY)) == ("off", "0")


async def test_bus_problem(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, monkeypatch
) -> None:
    entry = await setup_gateway()
    check = entry.runtime_data.health
    await check.async_refresh()
    assert (state(hass, BUS), state(hass, CONNECTION)) == ("off", "on")
    monkeypatch.setattr(coordinator, "NO_ANSWER_TIME", 0)
    # A disturbance that passes by itself does not count.
    gateway.bus_glitch = 2
    await check.async_refresh()
    assert check.reliable
    gateway.bus_fault = True
    await check.async_refresh()
    assert state(hass, BUS) == "off"
    await check.async_refresh()
    assert state(hass, BUS) == "on"
    # The lamps cannot answer, but it is not their fault.
    for _ in range(3):
        await refresh(entry)
    assert (state(hass, PROBLEM), state(hass, SUMMARY)) == ("off", "0")
    gateway.bus_fault = False
    await check.async_refresh()
    assert state(hass, BUS) == "off"


async def test_gateway_that_cannot_tell(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway
) -> None:
    gateway.bus_fault = None
    entry = await setup_gateway()
    await entry.runtime_data.health.async_refresh()
    assert (state(hass, BUS), state(hass, CONNECTION)) == ("unknown", "on")


async def test_gateway_connection(
    hass: HomeAssistant, gateway: FakeGateway, setup_gateway, monkeypatch
) -> None:
    entry = await setup_gateway()
    monkeypatch.setattr(coordinator, "NO_ANSWER_TIME", 0)
    port = gateway.port
    await gateway.stop()
    check: health.GatewayHealth = entry.runtime_data.health
    await check.async_refresh()
    await refresh(entry)
    assert (state(hass, BUS), state(hass, CONNECTION)) == ("unavailable", "off")
    assert state(hass, PROBLEM) == "off"
    await gateway.start(port)
    await asyncio.sleep(0.15)
    await check.async_refresh()
    assert (state(hass, BUS), state(hass, CONNECTION)) == ("off", "on")
