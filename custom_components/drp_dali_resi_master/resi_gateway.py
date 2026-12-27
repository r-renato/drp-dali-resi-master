"""DALI commands of the RESI gateways, on top of the ASCII transport.

Levels and colour channels are raw DALI values: 0-254, where 255 is MASK
("no value" when read, "do not change" when written).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import IntEnum

from .resi_client import (
    Poll,
    PollPriority,
    PollQueue,
    Reply,
    ResiClient,
    ResiCommandError,
)

MASK = 255
MASK16 = 65535
MAX_LEVEL = 254

DEVICE_TYPES = {
    0: "Fluorescent lamp control gear",
    1: "Self-contained emergency lamp control gear",
    2: "Discharge (HID) lamp control gear",
    3: "Low-voltage halogen lamp control gear",
    4: "Incandescent lamp dimmer",
    5: "DC voltage lamp dimmer (0/1-10V)",
    6: "LED lamp control gear",
    7: "Switching (relay) control gear",
    8: "Color lamp control gear",
    15: "Load referencing",
    16: "Thermal gear protection",
    17: "Dimming curve selection",
    19: "Centrally supplied emergency operation",
    20: "Demand response",
    21: "Thermal lamp protection",
    23: "Non-replaceable light source",
    255: "Multiple device types",
}


class Query(IntEnum):
    """DALI query opcodes (IEC 62386-102)."""

    STATUS = 0x90
    VERSION = 0x97
    CONTENT_DTR = 0x98
    DEVICE_TYPE = 0x99
    PHYSICAL_MINIMUM = 0x9A
    ACTUAL_LEVEL = 0xA0
    MAX_LEVEL = 0xA1
    MIN_LEVEL = 0xA2
    POWER_ON_LEVEL = 0xA3
    BUS_FAILURE_LEVEL = 0xA4
    FADE = 0xA5
    GROUPS_0_7 = 0xC0
    GROUPS_8_15 = 0xC1


class Store(IntEnum):
    """DALI commands that store the DTR as a setting; they are sent twice."""

    MAX_LEVEL = 0x2A
    MIN_LEVEL = 0x2B
    BUS_FAILURE_LEVEL = 0x2C
    POWER_ON_LEVEL = 0x2D
    FADE_TIME = 0x2E
    FADE_RATE = 0x2F


# Message for all the lamps: it only fills their DTR, a temporary register.
_SET_DTR = 0xA300
OFF = 0x00
RECALL_MAX_LEVEL = 0x05
# Commands that change the light: off, up, down, steps, limits, last level...
_LAST_LIGHT_COMMAND = 0x0A
_SCENES = range(0x10, 0x20)

# Messages read from the ring buffer before the rest of the polling goes on.
# Reading the colour of a single lamp adds about 20 of them.
RING_BURST = 64


# Flags of the messages in the ring buffer.
RECEIVED = 2
COLLIDED = (3, 4)


@dataclass(frozen=True, slots=True)
class Telegram:
    """A message seen on the DALI bus."""

    counter: int
    received: bool  # False when it was sent by the gateway itself
    bits: int
    frame: int
    collided: bool = False

    @property
    def is_touch(self) -> bool:
        """Return if it comes from a wall switch, or destroyed one of its messages."""
        return self.collided or (
            self.received and decode_frame(self.bits, self.frame) is not None
        )


@dataclass(frozen=True, slots=True)
class BusCommand:
    """A command for a lamp, a DALI group or, with neither, all the lamps."""

    lamp: int | None = None
    group: int | None = None
    # Level that the lamps will reach, None when it depends on each lamp.
    level: int | None = None


def decode_frame(bits: int, frame: int) -> BusCommand | None:
    """Decode a command that changes the light; None for any other message."""
    if bits != 16:
        return None
    address, value = frame >> 8 & 0xFF, frame & 0xFF
    if address & 1:
        if value == OFF:
            level = 0
        elif value == RECALL_MAX_LEVEL:
            level = MAX_LEVEL
        elif value <= _LAST_LIGHT_COMMAND or value in _SCENES:
            level = None
        else:
            return None
    else:
        level = None if value == MASK else value
    if address < 0x80:
        return BusCommand(lamp=address >> 1, level=level)
    if address < 0xA0:
        return BusCommand(group=address >> 1 & 0x0F, level=level)
    if address >= 0xFE:
        return BusCommand(level=level)
    return None


class ResiGateway:
    """Typed access to the lamps behind a gateway."""

    def __init__(self, client: ResiClient) -> None:
        """Initialise the gateway."""
        self.client = client
        # Held by the lamp that is being read.
        self.reading = PollQueue(client.quiet_for)

    async def version(self) -> str:
        """Return the firmware version of the gateway."""
        reply = await self.client.request("#VERSION", "VERSION")
        return ".".join(reply.fields)

    async def bus_error(self) -> bool | None:
        """Return if the DALI bus is out of order; None if the gateway cannot tell.

        It is so with a short circuit, an overload or no DALI power supply.
        """
        try:
            reply = await self.client.request(
                "#DALI BUS ERROR", "DBERR", poll=Poll.SOON
            )
        except ResiCommandError as err:
            # The same words are used to reject any command while it lasts.
            return True if "BUS ERROR" in str(err).partition("(")[2] else None
        value = _int(reply.fields[0]) if reply.fields else None
        return None if value is None else value != 0

    async def query(
        self, lamp: int, query: Query, *, poll: PollPriority | None = None
    ) -> int | None:
        """Send a DALI query; None when the lamp does not answer."""
        return self._answer(
            await self.client.request(_question(lamp, query), "OK", poll=poll)
        )

    async def store(
        self,
        lamp: int,
        command: Store,
        value: int,
        query: Query,
        is_done: Callable[[int], bool],
    ) -> tuple[int | None, int | None]:
        """Store a setting in one lamp, unless it is already done.

        Return what ``query`` reads before and after. The value goes first to the
        DTR, which the colour commands use too: nothing else can be sent until the
        end. A lamp may miss any of the messages, so the DTR is read before
        storing it: a wrong value is never stored.
        """
        async with self.client.exclusive(Poll.SOON) as send:

            async def ask(query: Query) -> int | None:
                return self._answer(await send(_question(lamp, query), "OK"))

            before = await ask(query)
            if before is None:
                # It was asleep; now it is not.
                before = await ask(query)
            if before is None or is_done(before):
                return before, before
            await send(f"#DALI CMD16:0x{_SET_DTR | value:04X}", "OK")
            if await ask(Query.CONTENT_DTR) != value:
                return before, before
            await send(f"#LAMP COMMAND REPEAT:{lamp}=0x{command:02X}", "OK")
            return before, await ask(query)

    def _answer(self, reply: Reply) -> int | None:
        if reply.fields and reply.fields[0] == "2":
            # Not an answer: a wall switch was touched in the meantime.
            self.client.hold_polling()
        # Flag 1 is an 8 bit answer; a bus collision also uses it, with 0x20FF.
        if len(reply.fields) < 2 or reply.fields[0] != "1":
            return None
        value = _int(reply.fields[1])
        return value if value is not None and 0 <= value <= 255 else None

    async def off(self, lamp: int) -> None:
        """Switch a lamp off."""
        await self.client.request(f"#LAMP OFF:{lamp}", "OK")

    async def recall_max(self, lamp: int) -> None:
        """Switch a lamp on at its maximum level."""
        await self.client.request(
            f"#LAMP COMMAND:{lamp}=0x{RECALL_MAX_LEVEL:02X}", "OK"
        )

    async def set_level(self, lamp: int, level: int) -> None:
        """Set the level of a lamp."""
        await self.client.request(f"#LAMP ARC POWER:{lamp}={level}", "OK")

    async def set_kelvin(self, lamp: int, level: int, kelvin: int) -> None:
        """Set level and colour temperature of a DT8 Tc lamp."""
        await self.client.request(f"#LAMP TC KELVIN:{lamp},{level},{kelvin}", "OK")

    async def get_kelvin(
        self, lamp: int, *, poll: PollPriority | None = None
    ) -> int | None:
        """Return the colour temperature of a DT8 Tc lamp."""
        reply = await self.client.request(f"#LAMP QUERY TC:{lamp}", "LQTC", poll=poll)
        # Seen so far, all with mirek as the third field:
        #   lamp,power,mirek,kelvin          (documented)
        #   lamp,power,mirek,0xMIREK,kelvin  (example of the manual, 4.0.0)
        #   lamp,powermirek,0xMIREK,kelvin   (real gateway, 4.0.1: no comma)
        if len(reply.fields) < 3:
            return None
        mirek = _int(reply.fields[2])
        if mirek is None or not 0 < mirek < MASK16:
            return None
        return round(1_000_000 / mirek)

    async def set_channels(
        self, lamp: int, level: int, channels: Sequence[int]
    ) -> None:
        """Set level and R, G, B[, W[, A]] of a DT8 RGBWAF lamp."""
        values = ",".join(str(value) for value in (lamp, level, *channels))
        await self.client.request(f"#LAMP RGBWAF:{values}", "OK")

    async def get_channels(
        self, lamp: int, count: int, *, poll: PollPriority | None = None
    ) -> tuple[int, ...] | None:
        """Return the first channels of a DT8 RGBWAF lamp."""
        reply = await self.client.request(
            f"#LAMP QUERY RGBWAF:{lamp},{count}", "LQRGBWAF", poll=poll
        )
        channels = tuple(_int(value) for value in reply.fields[2 : 2 + count])
        if len(channels) < count or any(
            value is None or not 0 <= value <= MAX_LEVEL for value in channels
        ):
            return None
        return channels  # type: ignore[return-value]

    async def read_ring(self, last: int | None) -> list[Telegram]:
        """Read some of the messages seen on the bus, oldest first.

        ``last`` is the counter of the last message already read. The last message
        is repeated when there are no new ones, and it stops there.
        """

        def repeated(reply: Reply) -> bool:
            nonlocal last
            counter = _int(reply.fields[0]) if reply.fields else None
            if counter == last:
                return True
            last = counter
            # At once, before the polling that waits for its turn goes on.
            if (telegram := _telegram(reply)) and telegram.is_touch:
                self.client.hold_polling()
            return False

        replies = await self.client.poll_series(
            "#CHECK TELEGRAM RING",
            "CTR",
            RING_BURST,
            repeated,
        )
        return [telegram for reply in replies if (telegram := _telegram(reply))]


def _question(lamp: int, query: Query) -> str:
    return f"#LAMP COMMAND ANSWER:{lamp}=0x{query:02X}"


def _telegram(reply: Reply) -> Telegram | None:
    values = [_int(value) for value in reply.fields[:4]]
    if len(values) < 4 or None in values:
        return None
    counter, flag, bits, frame = values
    return Telegram(counter, flag == RECEIVED, bits, frame, flag in COLLIDED)  # type: ignore[arg-type]


def _int(value: str) -> int | None:
    try:
        return int(value, 0)
    except ValueError:
        return None
