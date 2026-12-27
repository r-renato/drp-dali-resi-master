"""In-memory RESI DALI gateway speaking the ASCII protocol over real TCP.

It follows the command list of the RESI-L-DALI-SIO,ETH manual (firmware 4.0.0).
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import re

NO_ANSWER = "OK:9,99,0x63"
_REQUEST = re.compile(r"^#([A-Z0-9 ]+?)(?::(.*))?$")


@dataclass
class FakeLamp:
    """One DALI control gear."""

    device_type: int = 6
    level: int = 0
    min_level: int = 1
    max_level: int = 254
    mirek: int = 250
    channels: list[int] = field(default_factory=lambda: [10, 20, 30, 40, 50, 0])
    present: bool = True
    fading: bool = False
    failure: bool = False
    gear_failure: bool = False
    ignore_off: int = 0
    groups: int = 0
    asleep: int = 0  # Messages for its groups that it will miss
    power_on_level: int = 254
    physical_min_level: int = 1
    bus_failure_level: int | None = 254
    fade: int = 0x07
    dtr: int = 0
    deaf: bool = False  # It never obeys
    # Seen on real ones, against the standard.
    lit_by_minimum: bool = False
    lit_by_power: bool = False


class FakeGateway:
    """Fake gateway with a few knobs to reproduce faults."""

    def __init__(self, lamps: dict[int, FakeLamp]) -> None:
        self.lamps = lamps
        self.requests: list[str] = []
        self.raw = bytearray()
        self.connections = 0
        self.unit_prefix = False
        self.bus_delay = 0.0  # Time taken by a question on the DALI bus
        self.on_bus = False
        self.collisions = False
        self.lost_touches = 0
        self.silent = False
        self.bus_fault: bool | None = False  # None: the command is not known
        self.mute_next = 0
        self.reject_next = 0
        self.no_answer_next = 0
        # Parts of the requests that the lamps will miss, once each.
        self.missed: list[str] = []
        self.short_tc = False
        self.glued_tc = False
        self.lose_level = 0
        self.require_wakeup = False
        self.port = 0
        self._clients: set[asyncio.Task[None]] = set()
        self.delay = 0.0
        self.miss_delay = 0.0  # How long it waits for a lamp that does not answer
        self.bus_glitch = 0  # Checks that find a problem which then passes
        self.ring: deque[str] = deque(maxlen=255)
        self.ring_counter = 0
        self.last_ring = "CTR:0,1,16,0x00000000,0"
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self, port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]

    def drop_clients(self) -> None:
        for writer in list(self._writers):
            writer.close()

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            self.drop_clients()
            if self._clients:
                await asyncio.wait(self._clients)
            self._server = None

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connections += 1
        self._writers.add(writer)
        task = asyncio.current_task()
        assert task is not None
        self._clients.add(task)
        task.add_done_callback(self._clients.discard)
        buffer = b""
        awake = False
        try:
            while data := await reader.read(1024):
                self.raw += data
                buffer += data
                while b"\r" in buffer:
                    line, buffer = buffer.split(b"\r", 1)
                    if not line:
                        awake = True
                        continue
                    request = line.decode()
                    if request != "#CHECK TELEGRAM RING":
                        self.requests.append(request)
                    if self.silent or (self.require_wakeup and not awake):
                        continue
                    if self.mute_next:
                        self.mute_next -= 1
                        continue
                    awake = False
                    ring = request == "#CHECK TELEGRAM RING"
                    self.on_bus = "LAMP" in request
                    await asyncio.sleep(
                        self.delay if ring else self.bus_delay or self.delay
                    )
                    prefix = "#255," if self.unit_prefix else "#"
                    reply = self._handle(request)
                    # The gateway waits for an answer longer than the bus is busy.
                    self.on_bus = False
                    if reply == NO_ANSWER:
                        await asyncio.sleep(self.miss_delay)
                    writer.write(f"{prefix}{reply}\r".encode())
        except ConnectionError:
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    def _handle(self, request: str) -> str:
        if self.reject_next and "LAMP" in request:
            self.reject_next -= 1
            return "ERR"
        if self.no_answer_next and "ANSWER" in request:
            self.no_answer_next -= 1
            return NO_ANSWER
        match = _REQUEST.match(request)
        if not match:
            return "ERR"
        name, arguments = match.groups()
        if name == "CHECK TELEGRAM RING":
            if self.ring:
                self.last_ring = self.ring.popleft()
            return self.last_ring
        if name == "DALI BUS ERROR":
            if self.bus_glitch:
                self.bus_glitch -= 1
                return "DBERR:1,0x1"
            if self.bus_fault is None:
                return "ERR"
            return f"DBERR:{int(self.bus_fault)},0x{int(self.bus_fault):X}"
        if self.bus_fault and "LAMP" in name:
            return "ERR:DALI BUS ERROR"
        if name == "VERSION":
            return "VERSION:4.0.0"
        for part in self.missed:
            if part in request:
                self.missed.remove(part)
                return NO_ANSWER if "ANSWER" in request else "OK"
        if name == "DALI CMD16":
            frame = int(arguments, 0)
            self.record(1, 16, frame)
            if frame >> 8 == 0xA3:
                for lamp in self.lamps.values():
                    lamp.dtr = frame & 255
            return "OK"
        handler = getattr(self, "_" + name.lower().replace(" ", "_"), None)
        if handler is None or not arguments:
            return "ERR"
        args = re.split("[=,]", arguments)
        lamp = self.lamps.get(int(args[0]), FakeLamp(present=False))
        values = [int(v, 0) if "." not in v else 0 for v in args[1:]]
        reply = handler(int(args[0]), lamp, values)
        if name.startswith("LAMP COMMAND"):
            self.record(1, 16, (int(args[0]) << 1 | 1) << 8 | values[0])
        if reply.startswith("OK:1,"):
            self.record(2, 8, int(reply.split(",")[1]))
        if name.startswith("LAMP QUERY"):
            # On the bus the colour of a lamp takes many messages.
            for _ in range(5):
                self.record(1, 16, 0xA3E9)
                self.record(1, 16, 0xC108)
                self.record(1, 16, (int(args[0]) << 1 | 1) << 8 | 0xFA)
                self.record(2, 8, 254)
        return reply

    def record(self, flag: int, bits: int, frame: int) -> None:
        self.ring_counter += 1
        self.ring.append(f"CTR:{self.ring_counter},{flag},{bits},0x{frame:08x},10")

    def wall_switch(self, group: int, value: int, *, command: bool = False) -> None:
        """Somebody touches a switch: the gateway is not involved."""
        if self.collisions and self.on_bus:
            # The message of the switch is destroyed: nobody hears it.
            self.lost_touches += 1
            self.record(3, 6, 0x3E)
            return
        self.record(2, 16, (0x80 | group << 1 | command) << 8 | value)
        for lamp in self.lamps.values():
            if lamp.groups >> group & 1:
                if lamp.asleep:
                    lamp.asleep -= 1
                elif not command:
                    self._set(lamp, value)
                elif lamp.level:
                    self._set(lamp, lamp.level + (10 if value == 1 else -10))

    @staticmethod
    def _set(lamp: FakeLamp, level: int) -> None:
        if lamp.present and level != 255:
            lamp.level = min(max(level, lamp.min_level), lamp.max_level) if level else 0

    def _lamp_off(self, _addr: int, lamp: FakeLamp, _values: list[int]) -> str:
        if lamp.ignore_off:
            lamp.ignore_off -= 1
        else:
            self._set(lamp, 0)
        return "OK"

    def _lamp_arc_power(self, _addr: int, lamp: FakeLamp, values: list[int]) -> str:
        self._set(lamp, values[0])
        return "OK"

    _lamp_level = _lamp_arc_power

    def _lamp_command(self, addr: int, lamp: FakeLamp, values: list[int]) -> str:
        if values[0] == 0x00:
            return self._lamp_off(addr, lamp, [])
        if values[0] == 0x05:
            self._set(lamp, lamp.max_level)
        return "OK"

    def _lamp_command_repeat(self, addr: int, lamp: FakeLamp, values: list[int]) -> str:
        """Store the DTR as a control gear does (IEC 62386-102)."""
        command, value = values[0], lamp.dtr
        if lamp.deaf or not lamp.present:
            return "OK"
        if command == 0x2A:
            lamp.max_level = max(min(value, 254), lamp.min_level)
        elif command == 0x2B:
            lamp.min_level = min(max(value, lamp.physical_min_level), lamp.max_level)
            if lamp.lit_by_minimum:
                lamp.level = max(lamp.level, lamp.min_level)
        elif command == 0x2C:
            lamp.bus_failure_level = value
        elif command == 0x2D:
            lamp.power_on_level = value
        elif command == 0x2E:
            lamp.fade = min(value, 15) << 4 | lamp.fade & 15
        elif command == 0x2F:
            lamp.fade = lamp.fade & 0xF0 | min(max(value, 1), 15)
        else:
            raise AssertionError(f"unexpected {command:#x} to {addr}")
        if lamp.level:
            self._set(lamp, lamp.level)
        return "OK"

    def _lamp_command_answer(self, _a: int, lamp: FakeLamp, values: list[int]) -> str:
        if not lamp.present:
            return NO_ANSWER
        status = (
            lamp.gear_failure
            | (lamp.failure << 1)
            | (bool(lamp.level) << 2)
            | (lamp.fading << 4)
        )
        answers = {
            0x90: status,
            0x91: 255,
            0x97: 8,
            0x98: lamp.dtr,
            0x99: lamp.device_type,
            0x9A: lamp.physical_min_level,
            0xA0: lamp.level,
            0xA1: lamp.max_level,
            0xA2: lamp.min_level,
            0xA3: lamp.power_on_level,
            0xA4: lamp.bus_failure_level,
            0xA5: lamp.fade,
            0xC0: lamp.groups & 255,
            0xC1: lamp.groups >> 8,
        }
        if (answer := answers.get(values[0])) is None:
            return NO_ANSWER
        return f"OK:1,{answer},0x{answer:02X}"

    def _lamp_tc_kelvin(self, _addr: int, lamp: FakeLamp, values: list[int]) -> str:
        self._set(lamp, values[0])
        lamp.mirek = round(1_000_000 / values[1])
        return "OK"

    def _lamp_query_tc(self, addr: int, lamp: FakeLamp, _values: list[int]) -> str:
        if not lamp.present:
            return "LQTC:ERR"
        kelvin = f"{1_000_000 / lamp.mirek:.3f}"
        if self.glued_tc:
            return f"LQTC:{addr},{lamp.level}{lamp.mirek},0x{lamp.mirek:04X},{kelvin}"
        if self.short_tc:
            return f"LQTC:{addr},{lamp.level},{lamp.mirek},{kelvin}"
        return f"LQTC:{addr},{lamp.level},{lamp.mirek},0x{lamp.mirek:04X},{kelvin}"

    def _lamp_rgbwaf(self, _addr: int, lamp: FakeLamp, values: list[int]) -> str:
        if self.lose_level:
            self.lose_level -= 1
        else:
            self._set(lamp, values[0])
        for index, value in enumerate(values[1:]):
            if value != 255:
                lamp.channels[index] = value
        return "OK"

    def _lamp_query_rgbwaf(self, addr: int, lamp: FakeLamp, values: list[int]) -> str:
        if not lamp.present:
            return "LQRGBWAF:ERR"
        channels = ",".join(str(v) for v in lamp.channels[: values[0]])
        return f"LQRGBWAF:{addr},{lamp.level},{channels}"
