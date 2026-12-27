"""Shared fixtures."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator

from homeassistant.core import HomeAssistant, ServiceCall
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components  # noqa: F401  (makes Home Assistant find this repo)
from custom_components.drp_dali_resi_master import (
    bus_monitor,
    coordinator,
    health,
    resi_client,
)
from custom_components.drp_dali_resi_master.const import DOMAIN

from .fake_gateway import FakeGateway, FakeLamp


@pytest.fixture(autouse=True)
def _setup(
    enable_custom_integrations: None,
    socket_enabled: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(coordinator, "VERIFY_DELAY", 0.05)
    monkeypatch.setattr(coordinator, "POWER_ON_DELAY", 0.05)
    monkeypatch.setattr(coordinator, "BUS_COMMAND_DELAY", 0.05)
    monkeypatch.setattr(coordinator, "BUS_LEVEL_DELAY", 0.05)
    monkeypatch.setattr(bus_monitor, "INTERVAL", 0.02)
    monkeypatch.setattr(bus_monitor, "ERROR_DELAY", 0.1)
    monkeypatch.setattr(health, "RETRY_DELAYS", (0.01, 0.01, 0.01))
    monkeypatch.setattr(resi_client, "QUIET_TIME", 0.1)
    monkeypatch.setattr(resi_client, "SPACE", 0.01)
    monkeypatch.setattr(resi_client, "RECONNECT_BACKOFF", 0.1)
    monkeypatch.setattr(resi_client, "REJECTED_RETRY_DELAYS", (0.01, 0.01, 0.01))
    # async_call_later defaults are bound at definition time.
    monkeypatch.setattr(
        coordinator.LampCoordinator._async_schedule_verify, "__defaults__", (0.05,)
    )


@pytest.fixture
async def gateway() -> AsyncGenerator[FakeGateway]:
    """Return a gateway with one lamp of each kind."""
    fake = FakeGateway(
        {
            0: FakeLamp(),
            1: FakeLamp(device_type=8, level=100),
            2: FakeLamp(device_type=8, level=100),
            3: FakeLamp(device_type=8, level=100),
            4: FakeLamp(device_type=7),
        }
    )
    await fake.start()
    yield fake
    await fake.stop()


def lamp(name: str, address: int, mode: str, **extra: object) -> dict:
    """Build the configuration of a lamp."""
    return {
        "name": name,
        "unique_id": f"id_{address}",
        "address": address,
        "color_mode": mode,
        "scan_interval": 3600,
        "min_kelvin": 2700,
        "max_kelvin": 6500,
        **extra,
    }


ALL_LAMPS = (
    lamp("Bri", 0, "brightness"),
    lamp("Cct", 1, "color_temp"),
    lamp("Rgb", 2, "rgb"),
    lamp("Rgbww", 3, "rgbww"),
    lamp("Relay", 4, "onoff"),
)


async def wait_read(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Wait for the first reading; the bus monitor never ends."""
    await hass.async_block_till_done()
    await wait_for(
        lambda: all(
            lamp.power != "on" or lamp.data or not lamp.last_update_success
            for lamp in entry.runtime_data.lamps
        )
    )
    await hass.async_block_till_done()


@pytest.fixture
def setup_gateway(
    hass: HomeAssistant, gateway: FakeGateway
) -> Callable[..., Awaitable[MockConfigEntry]]:
    """Return a function that sets up the fake gateway."""

    async def _setup_gateway(
        lamps: tuple[dict, ...] = ALL_LAMPS,
        zones: tuple[dict, ...] = (),
        wall_switches: tuple[dict, ...] = (),
    ) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            version=2,
            title="Gateway",
            unique_id=f"127.0.0.1:{gateway.port}",
            data={
                "host": "127.0.0.1",
                "port": gateway.port,
                "timeout": 0.3,
                "scan_interval": 3600,
                "version": "1.0.0",
                "lamps": list(lamps),
                "zones": list(zones),
                "wall_switches": list(wall_switches),
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await wait_read(hass, entry)
        return entry

    return _setup_gateway


class FakeRelay:
    """A switch that feeds some lamps, which take a while to start."""

    def __init__(self, hass: HomeAssistant, gateway: FakeGateway) -> None:
        self.hass = hass
        self.gateway = gateway
        self.entity_id = "switch.relay"
        self.addresses: list[int] = []
        self.dead: list[int] = []
        self.calls = 0
        self.broken = False
        self.start_delay = 0.2
        self._timer: asyncio.TimerHandle | None = None
        hass.services.async_register("switch", "turn_on", self._turn_on)

    async def _turn_on(self, call: ServiceCall) -> None:
        self.calls += 1
        if not self.broken:
            self.set(True)

    def cancel(self) -> None:
        """Forget the lamps that are starting."""
        if self._timer:
            self._timer.cancel()

    def set(self, on: bool) -> None:
        """Switch the relay."""

        def start() -> None:
            for address in self.addresses:
                if address not in self.dead:
                    lamp = self.gateway.lamps[address]
                    lamp.present, lamp.level = True, lamp.power_on_level
                    if lamp.lit_by_power:
                        lamp.level = max(lamp.level, lamp.min_level)

        if on:
            self._timer = self.hass.loop.call_later(self.start_delay, start)
        else:
            for address in self.addresses:
                self.gateway.lamps[address].present = False
                self.gateway.lamps[address].level = 0
        self.hass.states.async_set(self.entity_id, "on" if on else "off")


@pytest.fixture
def relay(hass: HomeAssistant, gateway: FakeGateway) -> Generator[FakeRelay]:
    """Return a relay."""
    fake = FakeRelay(hass, gateway)
    yield fake
    fake.cancel()


async def wait_for(condition: Callable[[], bool], timeout: float = 5) -> None:
    """Wait for a condition."""
    async with asyncio.timeout(timeout):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
