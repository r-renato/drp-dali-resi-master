"""Shared fixtures."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components  # noqa: F401  (makes Home Assistant find this repo)
from custom_components.drp_dali_resi_master import coordinator, resi_client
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


def lamp(name: str, address: int, mode: str, **extra: object) -> ConfigSubentryData:
    """Build a lamp subentry."""
    return ConfigSubentryData(
        data={
            "address": address,
            "color_mode": mode,
            "scan_interval": 3600,
            "min_kelvin": 2700,
            "max_kelvin": 6500,
            **extra,
        },
        subentry_type="lamp",
        title=name,
        unique_id=f"id_{address}",
    )


ALL_LAMPS = (
    lamp("Bri", 0, "brightness"),
    lamp("Cct", 1, "color_temp"),
    lamp("Rgb", 2, "rgb"),
    lamp("Rgbww", 3, "rgbww"),
    lamp("Relay", 4, "onoff"),
)


@pytest.fixture
def setup_gateway(
    hass: HomeAssistant, gateway: FakeGateway
) -> Callable[..., Awaitable[MockConfigEntry]]:
    """Return a function that sets up the fake gateway."""

    async def _setup_gateway(
        lamps: tuple[ConfigSubentryData, ...] = ALL_LAMPS,
    ) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="Gateway",
            unique_id=f"127.0.0.1:{gateway.port}",
            data={"host": "127.0.0.1", "port": gateway.port, "timeout": 0.3},
            subentries_data=lamps,
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        return entry

    return _setup_gateway


async def wait_for(condition: Callable[[], bool], timeout: float = 5) -> None:
    """Wait for a condition."""
    async with asyncio.timeout(timeout):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
