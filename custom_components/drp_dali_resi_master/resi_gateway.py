"""DALI commands of the RESI gateways, on top of the ASCII transport.

Levels and colour channels are raw DALI values: 0-254, where 255 is MASK
("no value" when read, "do not change" when written).
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import IntEnum

from .resi_client import ResiClient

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
}


class Query(IntEnum):
    """DALI query opcodes (IEC 62386-102)."""

    STATUS = 0x90
    VERSION = 0x97
    DEVICE_TYPE = 0x99
    PHYSICAL_MINIMUM = 0x9A
    ACTUAL_LEVEL = 0xA0
    MAX_LEVEL = 0xA1


RECALL_MAX_LEVEL = 0x05


class ResiGateway:
    """Typed access to the lamps behind a gateway."""

    def __init__(self, client: ResiClient) -> None:
        """Initialise the gateway."""
        self.client = client

    async def version(self) -> str:
        """Return the firmware version of the gateway."""
        reply = await self.client.request("#VERSION", "VERSION")
        return ".".join(reply.fields)

    async def query(self, lamp: int, query: Query, *, poll: bool = False) -> int | None:
        """Send a DALI query; None when the lamp does not answer."""
        reply = await self.client.request(
            f"#LAMP COMMAND ANSWER:{lamp}=0x{query:02X}", "OK", poll=poll
        )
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

    async def get_kelvin(self, lamp: int, *, poll: bool = False) -> int | None:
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
        self, lamp: int, count: int, *, poll: bool = False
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


def _int(value: str) -> int | None:
    try:
        return int(value, 0)
    except ValueError:
        return None
