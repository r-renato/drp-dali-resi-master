"""Transport and command decoding."""

import asyncio
from collections.abc import AsyncGenerator

import pytest

from custom_components.drp_dali_resi_master.resi_client import (
    PACED_THRESHOLD,
    Poll,
    PollQueue,
    Reply,
    ResiClient,
    ResiCommandError,
    ResiConnectionError,
    parse_reply,
)
from custom_components.drp_dali_resi_master.resi_gateway import Query, ResiGateway

from .fake_gateway import FakeGateway


@pytest.fixture
async def dali(gateway: FakeGateway) -> AsyncGenerator[ResiGateway]:
    client = ResiClient("127.0.0.1", gateway.port, 0.3)
    yield ResiGateway(client)
    await client.close()


@pytest.mark.parametrize(
    ("line", "reply"),
    [
        ("#OK\r", Reply("OK")),
        ("#255,OK\r", Reply("OK")),
        ("#OK:1,36,0x24\r", Reply("OK", ("1", "36", "0x24"))),
        ("#255,LQTC:0,127,150\r", Reply("LQTC", ("0", "127", "150"))),
        ("#LQTC:ERR\r", Reply("LQTC", ("ERR",))),
        ("\r", None),
        ("noise\r", None),
    ],
)
def test_parse_reply(line: str, reply: Reply | None) -> None:
    assert parse_reply(line) == reply


@pytest.mark.parametrize("prefix", [False, True])
@pytest.mark.parametrize("short_tc", [False, True])
async def test_reads(
    gateway: FakeGateway, dali: ResiGateway, prefix: bool, short_tc: bool
) -> None:
    gateway.unit_prefix, gateway.short_tc = prefix, short_tc
    assert await dali.version() == "4.0.0"
    assert await dali.query(1, Query.ACTUAL_LEVEL) == 100
    assert await dali.query(40, Query.STATUS) is None
    assert await dali.get_kelvin(1) == 4000
    assert await dali.get_kelvin(40) is None
    assert await dali.get_channels(2, 3) == (10, 20, 30)
    assert await dali.get_channels(40, 3) is None


async def test_masked_and_collision_values_are_unknown(
    gateway: FakeGateway, dali: ResiGateway
) -> None:
    gateway.lamps[2].channels[1] = 255
    assert await dali.get_channels(2, 3) is None
    gateway.lamps[1].level = 0x20FF
    assert await dali.query(1, Query.ACTUAL_LEVEL) is None


async def test_rejected_command(dali: ResiGateway) -> None:
    with pytest.raises(ResiCommandError):
        await dali.client.request("#NONSENSE", "OK")


async def test_reconnects_after_connection_loss(
    gateway: FakeGateway, dali: ResiGateway
) -> None:
    await dali.version()
    gateway.drop_clients()
    await dali.set_level(0, 50)
    assert gateway.lamps[0].level == 50
    assert gateway.connections == 2


async def test_gateway_restart(gateway: FakeGateway, dali: ResiGateway) -> None:
    await dali.version()
    port = gateway.port
    await gateway.stop()
    with pytest.raises(ResiConnectionError):
        await dali.version()
    await gateway.start(port)
    assert await dali.version() == "4.0.0"


async def test_lost_reply_is_retried(gateway: FakeGateway, dali: ResiGateway) -> None:
    gateway.mute_next = 1
    await dali.set_level(0, 50)
    assert gateway.requests == ["#LAMP ARC POWER:0=50"] * 2


async def test_silent_gateway(gateway: FakeGateway, dali: ResiGateway) -> None:
    gateway.silent = True
    with pytest.raises(ResiConnectionError):
        await dali.version()


async def test_slow_gateway_switches_to_paced_requests(
    gateway: FakeGateway, dali: ResiGateway
) -> None:
    gateway.require_wakeup = True
    for _ in range(PACED_THRESHOLD):
        assert await dali.version() == "4.0.0"
    gateway.requests.clear()
    assert await dali.version() == "4.0.0"
    assert len(gateway.requests) == 1


async def test_cancelled_request_does_not_shift_replies(
    gateway: FakeGateway, dali: ResiGateway
) -> None:
    await dali.version()
    task = asyncio.create_task(dali.query(1, Query.MAX_LEVEL))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await dali.query(1, Query.ACTUAL_LEVEL) == 100


async def test_commands_overtake_polling(
    gateway: FakeGateway, dali: ResiGateway
) -> None:
    await dali.client.connect()
    polls = [
        asyncio.create_task(dali.query(1, Query.STATUS, poll=Poll.ROUTINE))
        for _ in range(20)
    ]
    await asyncio.sleep(0)
    await dali.set_level(0, 50)
    assert gateway.requests.index("#LAMP ARC POWER:0=50") <= 2
    await asyncio.gather(*polls)


async def test_poll_queue_pause() -> None:
    """During a pause only the wall switches go; the others keep their order."""
    end = asyncio.get_running_loop().time() + 0.2
    queue = PollQueue(lambda: end - asyncio.get_running_loop().time())
    order = []

    async def wait(name: str, priority: Poll) -> None:
        async with queue.turn(priority):
            order.append(name)
            await asyncio.sleep(0)

    tasks = [
        asyncio.create_task(wait(name, priority))
        for name, priority in (
            ("routine", Poll.ROUTINE),
            ("soon", Poll.SOON),
            ("bus", Poll.BUS),
            ("first", Poll.FIRST),
        )
    ]
    await asyncio.sleep(0.05)
    assert order == ["bus"]
    await asyncio.gather(*tasks)
    assert order == ["bus", "first", "soon", "routine"]


async def test_poll_queue() -> None:
    """The most important first, even if it became so while it was waiting."""
    queue = PollQueue()
    order: list[str] = []
    changing = Poll.ROUTINE

    async def wait(name: str, priority) -> None:
        async with queue.turn(priority):
            order.append(name)

    async with queue.turn(Poll.ROUTINE):
        tasks = [
            asyncio.create_task(wait(name, priority))
            for name, priority in (
                ("first", Poll.ROUTINE),
                ("cancelled", Poll.BUS),
                ("second", Poll.ROUTINE),
                ("changed", lambda: changing),
                ("bus", Poll.BUS),
            )
        ]
        await asyncio.sleep(0)
        tasks[1].cancel()
        await asyncio.sleep(0)
        changing = Poll.SOON
    await asyncio.gather(*tasks, return_exceptions=True)
    assert order == ["bus", "changed", "first", "second"]
    # Cancelled just as its turn comes: the next one gets it.
    async with queue.turn(Poll.BUS):
        tasks = [asyncio.create_task(wait(name, Poll.BUS)) for name in "ab"]
        await asyncio.sleep(0)
    tasks[0].cancel()
    async with asyncio.timeout(1):
        await tasks[1]
        await wait("c", Poll.BUS)
    assert order[4:] == ["b", "c"]


async def test_colour_temperature_without_a_comma(
    gateway: FakeGateway, dali: ResiGateway
) -> None:
    """Firmware 4.0.1 replies #LQTC:30,254178,0x00B2,5617.978."""
    gateway.glued_tc = True
    gateway.lamps[1].level, gateway.lamps[1].mirek = 254, 178
    assert await dali.get_kelvin(1) == 5618


async def test_no_connection_after_close(gateway: FakeGateway) -> None:
    """A late request must not take the only socket of the gateway."""
    client = ResiClient("127.0.0.1", gateway.port, 0.3)
    await client.request("#VERSION", "VERSION")
    await client.close()
    with pytest.raises(ResiConnectionError):
        await client.request("#VERSION", "VERSION")
