"""Zones, groups, relays and wall switches."""

import asyncio
from itertools import pairwise
import re

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest

from custom_components.drp_dali_resi_master import (
    bus_monitor,
    coordinator,
    power,
    resi_client,
)
from custom_components.drp_dali_resi_master.light import from_dali
from custom_components.drp_dali_resi_master.resi_gateway import BusCommand, decode_frame

from .conftest import FakeRelay, lamp, wait_for
from .fake_gateway import NO_ANSWER, FakeGateway

ZONE = {
    "name": "Kitchen",
    "unique_id": "zone",
    "switch": "switch.relay",
    "wall_switch_power": True,
    "lamps": [
        lamp("Bri", 0, "brightness"),
        lamp("Cct", 1, "color_temp"),
        lamp("Rgb", 2, "rgb"),
        lamp("Relay", 4, "onoff"),
    ],
    "groups": [
        {"name": "Kitchen tavolo", "unique_id": "table", "lamps": [0, 1]},
        {"name": "Kitchen parete", "unique_id": "wall", "lamps": [4]},
    ],
}
ZONE_LIGHT = "light.zone_kitchen"
TABLE = "light.group_kitchen_tavolo"


async def call(hass: HomeAssistant, service: str, entity: str, **data: object) -> None:
    await hass.services.async_call(
        "light", service, {"entity_id": entity, **data}, blocking=True
    )


@pytest.fixture
async def kitchen(hass, gateway: FakeGateway, relay: FakeRelay, setup_gateway):
    """Return a function that sets up the zone."""
    relay.addresses = [0, 1, 2, 4]
    gateway.lamps[0].groups = gateway.lamps[1].groups = 1 << 2
    gateway.lamps[4].groups = 1 << 9

    async def _kitchen(on: bool, **zone: object):
        for address in relay.addresses:
            gateway.lamps[address].level = 0
        # DALI groups can only be read while the lamps have power.
        hass.states.async_set("switch.relay", "on")
        entry = await setup_gateway((), ({**ZONE, **zone},))
        if not on:
            relay.set(False)
            await hass.async_block_till_done()
        await asyncio.sleep(0.1)
        gateway.requests.clear()
        return entry

    return _kitchen


def levels(gateway: FakeGateway) -> list[int]:
    return [gateway.lamps[address].level for address in (0, 1, 2, 4)]


async def test_entities(hass: HomeAssistant, kitchen) -> None:
    entry = await kitchen(True)
    zone = hass.states.get(ZONE_LIGHT)
    assert zone.name == "Zone Kitchen"
    assert zone.attributes["group_entities"] == [
        "light.bri",
        "light.cct",
        "light.rgb",
        "light.relay",
    ]
    assert zone.attributes["supported_color_modes"] == ["brightness"]
    assert zone.attributes["power_supply"] == "on"
    wall = hass.states.get("light.group_kitchen_parete")
    assert wall.attributes["supported_color_modes"] == ["onoff"]
    assert hass.states.get("light.bri").attributes["lamp_dali_groups"] == [2]
    assert hass.states.get("light.relay").attributes["lamp_dali_groups"] == [9]
    sensor = hass.states.get("sensor.gateway_configuration_version")
    assert sensor.state == "1.0.0"
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [(d.name, d.model, d.sw_version) for d in devices] == [
        ("Gateway", "RESI-DALI-ETH", "4.0.0")
    ]
    assert {e.device_id for e in er.async_get(hass).entities.values()} == {
        devices[0].id
    }


async def test_group_commands(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    await kitchen(True)
    await call(hass, "turn_on", ZONE_LIGHT, brightness=128)
    # The lamp that is not dimmable is never set to a level in between.
    assert levels(gateway) == [127, 127, 127, 254]
    zone = hass.states.get(ZONE_LIGHT)
    assert (zone.state, zone.attributes["brightness"]) == ("on", 128)
    # All the lamps get their command before the first check.
    assert all("ANSWER" not in request for request in gateway.requests[:4])
    # Only single lamps are addressed: DALI groups belong to the wall switches.
    assert all(request.startswith("#LAMP ") for request in gateway.requests)

    await call(hass, "turn_on", "light.bri", brightness=from_dali(27))
    assert levels(gateway) == [27, 127, 127, 254]
    assert hass.states.get(TABLE).attributes["brightness"] == 78
    await call(hass, "turn_off", TABLE)
    assert levels(gateway) == [0, 0, 127, 254]
    assert hass.states.get(TABLE).state == "off"
    assert hass.states.get(ZONE_LIGHT).state == "on"
    await call(hass, "turn_off", ZONE_LIGHT)
    assert levels(gateway) == [0, 0, 0, 0]
    assert hass.states.get(ZONE_LIGHT).state == "off"
    assert hass.states.get("switch.relay").state == "on"


async def test_group_without_power(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay
) -> None:
    await kitchen(False)
    for entity in (ZONE_LIGHT, TABLE, "light.bri"):
        state = hass.states.get(entity)
        assert (state.state, state.attributes["power_supply"]) == ("off", "off")
    await call(hass, "turn_off", ZONE_LIGHT)
    assert not gateway.requests
    await call(hass, "turn_on", TABLE, brightness=128)
    assert levels(gateway)[:2] == [127, 127]
    # The others lit up with the power and are switched off again.
    await wait_for(lambda: levels(gateway) == [127, 127, 0, 0])
    await asyncio.sleep(0.3)
    assert levels(gateway) == [127, 127, 0, 0]
    assert relay.calls == 1
    assert hass.states.get("light.rgb").state == "off"
    assert hass.states.get(TABLE).attributes["brightness"] == 128
    assert hass.states.get(TABLE).attributes["power_supply"] == "on"


async def test_single_lamp_without_power(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    await kitchen(False)
    await call(hass, "turn_on", "light.rgb", rgb_color=[255, 0, 0], brightness=100)
    await wait_for(lambda: levels(gateway) == [0, 0, 100, 0])
    await asyncio.sleep(0.2)
    assert levels(gateway) == [0, 0, 100, 0]
    assert gateway.lamps[2].channels[:3] == [254, 0, 0]


async def test_two_lamps_together_without_power(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay
) -> None:
    await kitchen(False)
    await asyncio.gather(
        call(hass, "turn_on", "light.bri", brightness=50),
        call(hass, "turn_on", "light.relay"),
    )
    await asyncio.sleep(0.3)
    assert levels(gateway) == [50, 0, 0, 254]
    assert relay.calls == 1


async def test_relay_switched_on_by_others(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay, monkeypatch
) -> None:
    """The lamps that light up by themselves are left alone."""
    await kitchen(False)
    monkeypatch.setattr(coordinator, "MISS_RETRY_DELAY", 0.05)
    monkeypatch.setattr(coordinator, "UNAVAILABLE_RETRY_DELAY", 0.05)
    gateway.lamps[1].power_on_level = 50
    relay.set(True)
    await wait_for(lambda: hass.states.get("light.cct").state == "on")
    await asyncio.sleep(0.3)
    assert levels(gateway) == [254, 50, 254, 254]


async def test_lamp_that_never_answers(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay, monkeypatch
) -> None:
    monkeypatch.setattr(coordinator, "POWER_ON_TIMEOUT", 0.6)
    monkeypatch.setattr(coordinator, "MISS_RETRY_DELAY", 0.05)
    await kitchen(False)
    relay.dead = [0]
    await call(hass, "turn_on", TABLE, brightness=128)
    assert gateway.lamps[1].level == 127
    await wait_for(lambda: hass.states.get("light.bri").state == "unavailable")
    table = hass.states.get(TABLE)
    assert (table.state, table.attributes["brightness"]) == ("on", 128)
    # Commands to the group do not bring it back by mistake.
    await call(hass, "turn_off", TABLE)
    assert hass.states.get(TABLE).state == "off"
    assert hass.states.get("light.bri").state == "unavailable"


@pytest.mark.parametrize("level", [254, 0])
async def test_lamp_that_misses_the_wall_switch(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, level: int
) -> None:
    """The command is repeated once, to that lamp only."""
    await kitchen(True)
    gateway.wall_switch(2, 254 - level)
    state = "off" if level else "on"
    await wait_for(lambda: hass.states.get(TABLE).state == state)
    await asyncio.sleep(0.4)
    gateway.requests.clear()
    gateway.lamps[1].asleep = 1
    gateway.wall_switch(2, level)
    await wait_for(lambda: gateway.lamps[1].level == level)
    await asyncio.sleep(0.4)
    commands = [r for r in gateway.requests if "ANSWER" not in r and "QUERY" not in r]
    assert len(commands) == 1
    assert commands[0].startswith("#LAMP ")
    assert ":1" in commands[0]
    assert levels(gateway) == [level, level, 0, 0]
    assert hass.states.get("light.cct").state == ("on" if level else "off")


async def test_no_question_while_a_switch_is_used(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    """A question sent together with a touch would destroy it."""
    monkeypatch.setattr(resi_client, "QUIET_TIME", 0.4)
    entry = await kitchen(True)
    await asyncio.sleep(0.5)
    gateway.bus_delay, gateway.collisions = 0.04, True
    gateway.wall_switch(2, 254)
    await asyncio.sleep(0.1)
    for number in range(8):
        for item in entry.runtime_data.lamps:
            entry.async_create_background_task(hass, item.async_refresh(), "poll")
        await asyncio.sleep(0.15)
        gateway.wall_switch(2, 254 * (number % 2))
    assert gateway.lost_touches == 0
    assert levels(gateway) == [254, 254, 0, 0]
    gateway.requests.clear()
    await wait_for(lambda: any("0xA0" in r for r in gateway.requests))
    await wait_for(lambda: hass.states.get(TABLE).state == "on")


async def test_a_collision_is_a_touch_too(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    monkeypatch.setattr(resi_client, "QUIET_TIME", 0.4)
    entry = await kitchen(True)
    await asyncio.sleep(0.5)
    gateway.record(3, 6, 0x3E)
    await asyncio.sleep(0.1)
    gateway.requests.clear()
    entry.async_create_background_task(
        hass, entry.runtime_data.lamps[0].async_refresh(), "poll"
    )
    await asyncio.sleep(0.15)
    assert gateway.requests == []
    await wait_for(lambda: bool(gateway.requests))


async def test_commands_do_not_wait_for_the_quiet(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    await kitchen(True)
    monkeypatch.setattr(resi_client, "QUIET_TIME", 5)
    gateway.wall_switch(2, 0)
    await asyncio.sleep(0.1)
    async with asyncio.timeout(1):
        await call(hass, "turn_on", "light.bri", brightness=100)
    assert gateway.lamps[0].level > 0


async def test_polling_goes_on_if_the_bus_is_never_quiet(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    entry = await kitchen(True)
    monkeypatch.setattr(resi_client, "QUIET_TIME", 0.3)
    monkeypatch.setattr(resi_client, "MAX_QUIET_TIME", 0.5)
    gateway.requests.clear()
    entry.async_create_background_task(
        hass, entry.runtime_data.lamps[0].async_refresh(), "poll"
    )
    for _ in range(20):
        gateway.record(3, 6, 0x3E)
        await asyncio.sleep(0.05)
    assert gateway.requests


async def test_lamp_asleep_again_before_the_repetition(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    """A lamp that sleeps after a silence would miss the repetition as well."""
    entry = await kitchen(True)
    gateway.wall_switch(2, 254)
    await wait_for(lambda: hass.states.get(TABLE).state == "on")
    await asyncio.sleep(0.4)
    bus = entry.runtime_data.bus
    catch_up, handle, heard = bus.async_catch_up, gateway._handle, 0.0

    async def slow_catch_up() -> bool:
        done = await catch_up()
        await asyncio.sleep(0.2)
        return done

    def sleepy(request: str) -> str:
        nonlocal heard
        if not re.match(r"#LAMP [A-Z ]+:1(=|$)", request):
            return handle(request)
        now = asyncio.get_running_loop().time()
        asleep, heard = now - heard > 0.15, now
        if asleep:
            return NO_ANSWER if "ANSWER" in request else "OK"
        return handle(request)

    monkeypatch.setattr(bus, "async_catch_up", slow_catch_up)
    monkeypatch.setattr(gateway, "_handle", sleepy)
    gateway.lamps[1].asleep = 1
    gateway.wall_switch(2, 0)
    await wait_for(lambda: gateway.lamps[1].level == 0)
    await wait_for(lambda: hass.states.get("light.cct").state == "off")


async def test_lamps_that_heard_the_wall_switch_get_nothing(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    gateway.lamps[1].max_level = 190
    await kitchen(True)
    for group, value, command in ((2, 254, False), (9, 254, False), (2, 2, True)):
        gateway.wall_switch(group, value, command=command)
        await asyncio.sleep(0.4)
    assert all("ANSWER" in r or "QUERY" in r for r in gateway.requests)


async def test_newer_touch_wins_over_the_repetition(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    await kitchen(True)
    gateway.lamps[1].asleep = 1
    gateway.wall_switch(2, 254)
    gateway.wall_switch(2, 0)
    await asyncio.sleep(0.6)
    assert levels(gateway) == [0, 0, 0, 0]
    assert hass.states.get(TABLE).state == "off"
    assert all("ANSWER" in r or "QUERY" in r for r in gateway.requests)


async def test_not_dimmable_lamp_never_gets_a_level_in_between(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    await kitchen(True)
    gateway.lamps[4].asleep = 1
    gateway.wall_switch(9, 100)
    await asyncio.sleep(0.4)
    assert all("ANSWER" in r for r in gateway.requests)


async def test_wall_switch_does_not_revive_a_dead_lamp(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch, caplog
) -> None:
    """As seen on the real bus with a lamp that never answers."""
    monkeypatch.setattr(coordinator, "MISS_RETRY_DELAY", 0.05)
    entry = await kitchen(True)
    gateway.lamps[0].present = False
    await entry.runtime_data.lamps[0].async_refresh()
    await wait_for(lambda: hass.states.get("light.bri").state == "unavailable")
    caplog.clear()
    gateway.requests.clear()
    for level in (254, 0, 254):
        gateway.wall_switch(2, level)
        await asyncio.sleep(0.15)
    await wait_for(lambda: hass.states.get("light.cct").state == "on")
    assert hass.states.get("light.bri").state == "unavailable"
    assert "recovered" not in caplog.text
    assert not [r for r in gateway.requests if r.startswith("#LAMP COMMAND ANSWER:0=")]
    assert "1 Cct (power on)" in caplog.text


async def test_dead_lamp_does_not_delay_the_others(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay, monkeypatch
) -> None:
    monkeypatch.setattr(coordinator, "LATE_LAMP_TIMEOUT", 0.2)
    await kitchen(False)
    relay.dead = [0]
    async with asyncio.timeout(1.5):
        await call(hass, "turn_on", ZONE_LIGHT, brightness=128)
    zone = hass.states.get(ZONE_LIGHT)
    assert (zone.state, zone.attributes["brightness"]) == ("on", 128)
    assert levels(gateway) == [0, 127, 127, 254]


async def test_poll_that_answers_first_after_power_on(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    """The command is waiting for the lamp when polling finds it."""
    entry = await kitchen(False)
    monkeypatch.setattr(coordinator, "POWER_ON_POLL", 0.5)
    monkeypatch.setattr(coordinator, "POWER_ON_DELAY", 0.25)
    monkeypatch.setattr(coordinator, "VERIFY_DELAY", 60)
    monkeypatch.setattr(
        coordinator.LampCoordinator._async_schedule_verify, "__defaults__", (60,)
    )
    await call(hass, "turn_on", TABLE, brightness=128)
    assert hass.states.get(TABLE).attributes["brightness"] == 128
    await wait_for(lambda: hass.states.get("light.rgb").state == "off")
    for lamp_coordinator in entry.runtime_data.lamps:
        lamp_coordinator._async_cancel_verify()


async def test_broken_relay(
    hass: HomeAssistant, kitchen, relay: FakeRelay, monkeypatch
) -> None:
    monkeypatch.setattr(power, "RELAY_TIMEOUT", 0.1)
    await kitchen(False)
    relay.broken = True
    with pytest.raises(HomeAssistantError, match="switch.relay"):
        await call(hass, "turn_on", ZONE_LIGHT)
    hass.states.async_set("switch.relay", "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(ZONE_LIGHT).state == "unavailable"
    assert hass.states.get("light.bri").state == "unavailable"


# Frames seen on the real bus, and a few that must be ignored.
@pytest.mark.parametrize(
    ("bits", "frame", "command"),
    [
        (16, 0x84FE, BusCommand(group=2, level=254)),
        (16, 0x8600, BusCommand(group=3, level=0)),
        (16, 0x8702, BusCommand(group=3)),
        (16, 0x8508, BusCommand(group=2)),
        (16, 0x0B00, BusCommand(lamp=5, level=0)),
        (16, 0x0B05, BusCommand(lamp=5, level=254)),
        (16, 0xFF00, BusCommand(level=0)),
        (16, 0x84FF, BusCommand(group=2)),
        (16, 0x8513, BusCommand(group=2)),
        (16, 0x0B90, None),
        (16, 0x8520, None),
        (16, 0xA500, None),
        (8, 0x00FE, None),
        (24, 0x88840E, None),
    ],
)
def test_decode_frame(bits: int, frame: int, command: BusCommand | None) -> None:
    assert decode_frame(bits, frame) == command


async def test_wall_switch(hass: HomeAssistant, kitchen, gateway: FakeGateway) -> None:
    await kitchen(True)
    gateway.wall_switch(2, 254)
    await wait_for(lambda: hass.states.get(TABLE).state == "on")
    assert hass.states.get("light.bri").state == "on"
    assert hass.states.get("light.rgb").state == "off"
    for _ in range(3):
        gateway.wall_switch(2, 2, command=True)
    await wait_for(
        lambda: hass.states.get("light.bri").attributes["brightness"] == from_dali(224)
    )
    gateway.wall_switch(2, 0)
    await wait_for(lambda: hass.states.get(TABLE).state == "off")
    gateway.wall_switch(9, 254)
    await wait_for(lambda: hass.states.get("light.relay").state == "on")


async def test_wall_switch_while_the_bus_is_busy(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    """Our own messages are read as fast as they are made."""
    entry = await kitchen(True)
    await call(hass, "turn_on", "light.rgb")
    gateway.delay = 0.005

    async def poll() -> None:
        while True:
            await colour_lamp.async_refresh()

    colour_lamp = entry.runtime_data.lamps[2]
    tasks = [asyncio.create_task(poll())]
    try:
        await asyncio.sleep(2)
        async with asyncio.timeout(0.8):
            gateway.wall_switch(2, 254)
            await wait_for(lambda: hass.states.get(TABLE).state == "on")
        assert len(gateway.ring) < 100
    finally:
        for task in tasks:
            task.cancel()
        gateway.delay = 0


async def test_newer_command_replaces_the_older(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    """Quick touches must not make the lamps repeat what is no longer wanted."""
    await kitchen(True)
    gateway.delay = 0.05
    gateway.lamps[0].present = False  # Slow to answer: it would be repeated
    gateway.requests.clear()
    first = asyncio.create_task(call(hass, "turn_on", ZONE_LIGHT))
    await wait_for(lambda: "#LAMP COMMAND:0=0x05" in gateway.requests)
    # All of these arrive while the first command is still running.
    await asyncio.gather(
        first,
        *(
            call(hass, service, ZONE_LIGHT)
            for service in ("turn_off", "turn_on", "turn_off")
        ),
    )
    gateway.delay = 0
    sent = [
        request
        for request in gateway.requests
        if request.startswith(("#LAMP COMMAND:0=0x05", "#LAMP OFF:0"))
    ]
    assert sent[0] == "#LAMP COMMAND:0=0x05"
    assert set(sent[1:]) == {"#LAMP OFF:0"}
    assert levels(gateway) == [0, 0, 0, 0]
    assert hass.states.get("light.rgb").state == "off"


@pytest.mark.parametrize(("value", "level"), [(254, 254), (0, 254), (100, 100)])
async def test_wall_switch_without_power(
    hass: HomeAssistant,
    kitchen,
    gateway: FakeGateway,
    relay: FakeRelay,
    value: int,
    level: int,
) -> None:
    """Any touch means light, for the lamps of that switch only."""
    await kitchen(False)
    gateway.wall_switch(2, value)
    await wait_for(lambda: levels(gateway) == [level, level, 0, 0])
    await asyncio.sleep(0.3)
    assert levels(gateway) == [level, level, 0, 0]
    assert relay.calls == 1
    assert hass.states.get(TABLE).state == "on"


async def test_wall_switch_without_power_uses_dali_levels(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay
) -> None:
    """The level sent by a switch is not a brightness: it is not converted."""
    gateway.lamps[0].min_level = 50
    entry = await kitchen(True)
    await wait_for(lambda: entry.runtime_data.lamps[0].info.min_level == 50)
    relay.set(False)
    gateway.wall_switch(2, 100)
    await wait_for(lambda: levels(gateway) == [100, 100, 0, 0])


async def test_long_press_without_power(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay
) -> None:
    await kitchen(False)
    for _ in range(5):
        gateway.wall_switch(2, 2, command=True)
    await wait_for(lambda: levels(gateway) == [254, 254, 0, 0])
    assert relay.calls == 1


async def test_wall_switch_that_must_not_power(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay
) -> None:
    await kitchen(False, wall_switch_power=False)
    gateway.wall_switch(2, 254)
    await asyncio.sleep(0.3)
    assert relay.calls == 0


async def test_old_messages_do_not_power(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay, monkeypatch
) -> None:
    """What was touched while Home Assistant was away is history."""
    entry = await kitchen(False)
    assert await hass.config_entries.async_unload(entry.entry_id)
    for _ in range(10):
        gateway.wall_switch(2, 254)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await asyncio.sleep(0.3)
    assert relay.calls == 0
    port = gateway.port
    monkeypatch.setattr(bus_monitor, "STALE_AFTER", 0.2)
    await gateway.stop()
    await asyncio.sleep(0.3)
    gateway.wall_switch(2, 254)
    await gateway.start(port)
    await asyncio.sleep(0.5)
    assert relay.calls == 0
    gateway.wall_switch(2, 254)
    await wait_for(lambda: relay.calls == 1)


async def test_dali_groups_are_remembered(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, relay: FakeRelay, hass_storage
) -> None:
    entry = await kitchen(False)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await asyncio.sleep(0.2)
    # The relay is off: the groups come from the last reading.
    assert hass.states.get("light.bri").attributes["lamp_dali_groups"] == [2]
    gateway.wall_switch(2, 254)
    await wait_for(lambda: relay.calls == 1)


async def test_colour_is_not_read_after_a_touch(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    """It would keep the bus busy while the switch may be touched again."""
    monkeypatch.setattr(coordinator, "BUS_COLOR_PAUSE", 0.6)
    entry = await kitchen(True)
    lamp_1 = next(c for c in entry.runtime_data.lamps if c.address == 1)
    for value in (254, 0, 254):
        gateway.wall_switch(2, value)
        await wait_for(lambda v=value: lamp_1.data.level == v)
        await wait_for(lambda: "#LAMP COMMAND ANSWER:1=0xA0" in gateway.requests)
        await asyncio.sleep(0.1)
        assert "#LAMP QUERY TC:1" not in gateway.requests
        gateway.requests.clear()
    # The colour is not known yet: it is read when the switch is left alone.
    assert lamp_1.data.kelvin is None
    await wait_for(lambda: lamp_1.data.kelvin == 4000)
    gateway.requests.clear()
    gateway.wall_switch(2, 0)
    gateway.wall_switch(2, 254)
    await wait_for(lambda: "#LAMP COMMAND ANSWER:1=0xA0" in gateway.requests)
    await asyncio.sleep(0.8)
    assert "#LAMP QUERY TC:1" not in gateway.requests
    assert hass.states.get("light.cct").attributes["color_temp_kelvin"] == 4000


async def test_newer_touch_is_not_undone(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    """The lamp followed a touch that is still in the buffer of the gateway."""
    await kitchen(True)
    await asyncio.sleep(0.2)
    monkeypatch.setattr(bus_monitor, "INTERVAL", 0.4)
    gateway.wall_switch(2, 254)
    await wait_for(lambda: hass.states.get("light.bri").state == "on")
    await wait_for(lambda: "#LAMP COMMAND ANSWER:0=0xA0" in gateway.requests)
    await asyncio.sleep(0.5)
    gateway.requests.clear()
    gateway.wall_switch(2, 0)
    await wait_for(lambda: hass.states.get("light.bri").state == "off")
    # Touched again before the check, which finds the light on.
    gateway.wall_switch(2, 254)
    await wait_for(lambda: "#LAMP COMMAND ANSWER:0=0xA0" in gateway.requests)
    await wait_for(lambda: hass.states.get("light.bri").state == "on", 0.3)
    await asyncio.sleep(0.5)
    assert not any("OFF" in r or "ARC POWER" in r for r in gateway.requests)
    assert (gateway.lamps[0].level, gateway.lamps[1].level) == (254, 254)


async def test_no_repetition_if_the_bus_cannot_be_read(
    hass: HomeAssistant, kitchen, monkeypatch
) -> None:
    entry = await kitchen(True)
    bus = bus_monitor.BusMonitor(hass, entry, entry.runtime_data.gateway, [])
    monkeypatch.setattr(bus_monitor, "CATCH_UP_TIMEOUT", 0.05)
    assert await bus.async_catch_up() is False
    assert await entry.runtime_data.bus.async_catch_up() is True


async def test_touch_during_a_slow_round_of_readings(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    """Many silent lamps are being read: the switches go first."""
    entry = await kitchen(True)
    silent = [
        coordinator.LampCoordinator(
            hass, entry, entry.runtime_data.gateway, lamp(f"L{a}", a, "brightness")
        )
        for a in range(20, 40)
    ]
    gateway.miss_delay = 0.1
    tasks = [asyncio.create_task(lamp.async_refresh()) for lamp in silent]
    await asyncio.sleep(0.15)
    gateway.lamps[0].asleep = 1
    gateway.wall_switch(2, 254)
    # The whole round takes four seconds.
    await wait_for(lambda: hass.states.get("light.bri").state == "on", 0.5)
    await wait_for(lambda: gateway.lamps[0].level == 254, 1.2)
    assert not all(task.done() for task in tasks)
    gateway.miss_delay = 0
    await asyncio.gather(*tasks)
    for item in silent:
        item._async_cancel_verify()


async def test_repetition_is_not_forgotten(
    hass: HomeAssistant, kitchen, gateway: FakeGateway, monkeypatch
) -> None:
    """If the bus cannot be read in time the check is done again."""
    entry = await kitchen(True)
    bus = entry.runtime_data.bus
    catch_up, answers = bus.async_catch_up, [False, False]

    async def late() -> bool:
        return answers.pop() if answers else await catch_up()

    monkeypatch.setattr(bus, "async_catch_up", late)
    gateway.lamps[0].asleep = 1
    gateway.wall_switch(2, 254)
    await wait_for(lambda: gateway.lamps[0].level == 254, 2)
    assert not answers


async def test_a_lamp_is_read_in_one_go(
    hass: HomeAssistant, kitchen, gateway: FakeGateway
) -> None:
    """Otherwise it can fall asleep again between a request and the next."""
    entry = await kitchen(True)
    await asyncio.gather(*(lamp.async_refresh() for lamp in entry.runtime_data.lamps))
    read = [
        int(request.split(":")[1].split("=")[0].split(",")[0])
        for request in gateway.requests
        if request.startswith("#LAMP")
    ]
    changes = sum(a != b for a, b in pairwise(read))
    assert changes == len(set(read)) - 1
