"""Asyncio transport for the ASCII protocol of the RESI DALI gateways.

The gateway handles one request at a time over a plain TCP socket: a request is
``#COMMAND:ARGS<CR>`` and the reply is ``#NAME:FIELDS<CR>``, or
``#<unit>,NAME:FIELDS<CR>`` when the gateway adds its unit id.

This module does not depend on Home Assistant.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import IntEnum
import logging
import re

_LOGGER = logging.getLogger(__name__)

_REPLY = re.compile(r"^#(?:\d+,)?([A-Z0-9]+)(?::(.*))?$")

# After a failed connection, polling does not try again for this long.
RECONNECT_BACKOFF = 5.0
# Paced requests needed in a row before pacing becomes the default.
PACED_THRESHOLD = 3
# No polling for this long after a touch of a wall switch, nor for more than the
# second time without a break, however busy the bus is.
QUIET_TIME = 1.5
MAX_QUIET_TIME = 30.0
# Then, for a while, the questions leave room for another touch between them.
SPACED_TIME = 10.0
SPACE = 0.15
# Pauses before sending again a request that the gateway rejected.
REJECTED_RETRY_DELAYS = (0.1, 0.3, 0.8)


class ResiError(Exception):
    """Base error of the gateway."""


class ResiConnectionError(ResiError):
    """The gateway cannot be reached or does not reply."""


class ResiCommandError(ResiError):
    """The gateway rejected the request."""


@dataclass(frozen=True, slots=True)
class Reply:
    """A decoded reply line."""

    name: str
    fields: tuple[str, ...] = ()


def parse_reply(line: str) -> Reply | None:
    """Decode a reply line; return None when it is not a reply."""
    if not (match := _REPLY.match(line.strip())):
        return None
    name, fields = match.groups()
    return Reply(name, tuple(f.strip() for f in fields.split(",")) if fields else ())


class Poll(IntEnum):
    """Who goes first among the requests that nobody is waiting for."""

    BUS = 1  # Messages of the wall switches
    FIRST = 2  # Checks of the lamps that sometimes miss a message
    SOON = 3  # Checks of what has just been commanded
    ROUTINE = 4


# The importance of a request can change while it waits.
type PollPriority = Poll | Callable[[], Poll]


class PollQueue:
    """A lock that is given to the most important request, then to the oldest.

    ``pause`` tells for how long only the messages of the wall switches may go.
    Meanwhile the others wait in the queue, where they keep their importance.
    """

    def __init__(self, pause: Callable[[], float] = lambda: 0.0) -> None:
        """Initialise the lock."""
        self._pause = pause
        self._locked = False
        self._waiting: list[tuple[PollPriority, asyncio.Future[None]]] = []
        self._timer: asyncio.TimerHandle | None = None

    @asynccontextmanager
    async def turn(self, priority: PollPriority) -> AsyncGenerator[None]:
        """Hold the lock."""
        turn = asyncio.get_running_loop().create_future()
        self._waiting.append((priority, turn))
        if not self._locked:
            self._next()
        try:
            await turn
        except asyncio.CancelledError:
            # It may have just been given the lock, or be the only one waiting.
            if not turn.cancelled() or not self._locked:
                self._next()
            raise
        try:
            yield
        finally:
            self._next()

    def _next(self) -> None:
        """Give the lock to somebody, or leave it free."""
        self._locked = False
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._waiting = [item for item in self._waiting if not item[1].done()]
        if not self._waiting:
            return
        first = min(self._waiting, key=lambda item: _importance(item[0]))
        if _importance(first[0]) is not Poll.BUS and (wait := self._pause()) > 0:
            self._timer = asyncio.get_running_loop().call_later(wait, self._next)
            return
        self._waiting.remove(first)
        self._locked = True
        first[1].set_result(None)


def _importance(priority: PollPriority) -> Poll:
    return priority() if callable(priority) else priority


class ResiClient:
    """Serialised, self-reconnecting connection to one gateway."""

    def __init__(self, host: str, port: int, timeout: float = 3.0) -> None:
        """Initialise the client; no connection is opened here."""
        self.host = host
        self.port = port
        self._timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        # Every exchange holds _bus. Polling also queues on _poll first, so at
        # most one poll is ever ahead of a user command.
        self._bus = asyncio.Lock()
        self._poll = PollQueue(self._polling_pause)
        self._quiet_since = self._quiet_until = self._spaced_until = 0.0
        self._polled_at = 0.0
        self._retry_at = 0.0
        self._closed = False
        self._paced = False
        self._paced_rescues = 0

    @property
    def _now(self) -> float:
        return asyncio.get_running_loop().time()

    def hold_polling(self) -> None:
        """Leave the DALI bus alone for a while: somebody is using a wall switch.

        A question sent together with a touch destroys it, and who tries a switch
        touches it again within half a second to a second and a half. The messages already seen by
        the gateway are still read, as that does not use the bus.
        """
        now = self._now
        if now >= self._quiet_until:
            self._quiet_since = now
        self._quiet_until = min(now + QUIET_TIME, self._quiet_since + MAX_QUIET_TIME)
        self._spaced_until = self._quiet_until + SPACED_TIME

    def quiet_for(self) -> float:
        """Return for how long the bus must still be left alone."""
        return self._quiet_until - self._now

    def _polling_pause(self) -> float:
        """Return how long the polling must wait."""
        now = self._now
        until = self._quiet_until
        if now < self._spaced_until:
            until = max(until, self._polled_at + SPACE)
        return until - now

    async def connect(self) -> None:
        """Open the connection if it is not open."""
        async with self._bus:
            await self._ensure_connected()

    async def close(self) -> None:
        """Close the connection for good."""
        self._closed = True
        async with self._bus:
            await self._disconnect()

    async def request(
        self, command: str, expect: str, *, poll: PollPriority | None = None
    ) -> Reply:
        """Send a command and return the reply called ``expect``.

        The gateway sometimes rejects a valid request, for instance while the
        lamps are powering up, so a rejected request is sent again.
        """
        if poll is None:
            # Keep the bus while waiting: a newer command must not be undone by
            # the repetition of an older one.
            async with self._bus:
                return await self._retry_rejected(
                    lambda: self._request(command, expect)
                )
        return await self._retry_rejected(
            lambda: self._poll_request(command, expect, poll)
        )

    async def _retry_rejected(self, send: Callable[[], Awaitable[Reply]]) -> Reply:
        for delay in REJECTED_RETRY_DELAYS:
            try:
                return await send()
            except ResiCommandError as err:
                _LOGGER.debug("%s, trying again in %s s", err, delay)
            await asyncio.sleep(delay)
        return await send()

    async def poll_series(
        self, command: str, expect: str, limit: int, done: Callable[[Reply], bool]
    ) -> list[Reply]:
        """Send a command up to ``limit`` times, until ``done``.

        The rest of the polling waits, or it could add messages to the buffer of
        the gateway faster than they are read. User commands pass in between.
        """
        replies: list[Reply] = []
        async with self._poll.turn(Poll.BUS):
            while len(replies) < limit:
                async with self._bus:
                    self._check_backoff()
                    try:
                        reply = await self._request(command, expect)
                    except ResiCommandError:
                        if not replies:
                            raise
                        break
                replies.append(reply)
                if done(reply):
                    break
        return replies

    @asynccontextmanager
    async def exclusive(
        self, priority: PollPriority
    ) -> AsyncGenerator[Callable[[str, str], Awaitable[Reply]]]:
        """Send some requests in a row, with nothing else in between.

        It waits for its turn like the polling, so not while somebody is using a
        wall switch.
        """
        async with self._poll.turn(priority):
            try:
                async with self._bus:
                    self._check_backoff()
                    yield lambda command, expect: self._retry_rejected(
                        lambda: self._request(command, expect)
                    )
            finally:
                self._polled_at = self._now

    async def _poll_request(
        self, command: str, expect: str, priority: PollPriority
    ) -> Reply:
        async with self._poll.turn(priority):
            try:
                async with self._bus:
                    self._check_backoff()
                    return await self._request(command, expect)
            finally:
                self._polled_at = self._now

    def _check_backoff(self) -> None:
        if self._writer is None and asyncio.get_running_loop().time() < self._retry_at:
            raise ResiConnectionError(f"{self.host}:{self.port} is unreachable")

    async def _request(self, command: str, expect: str) -> Reply:
        error: Exception | None = None
        for attempt in range(2):
            await self._ensure_connected()
            paced = self._paced or isinstance(error, TimeoutError)
            try:
                async with asyncio.timeout(self._timeout + (1.0 if paced else 0.0)):
                    reply = await self._exchange(command, expect, paced)
            except TimeoutError as err:
                _LOGGER.debug("No reply to %s (attempt %s)", command, attempt + 1)
                error = err
            except (OSError, EOFError, asyncio.LimitOverrunError) as err:
                _LOGGER.debug("Connection lost during %s: %r", command, err)
                error = err
                await self._disconnect()
            except BaseException:
                # Cancelled half way: a late reply would be taken for the
                # answer to the next request, so start again from scratch.
                await self._disconnect()
                raise
            else:
                self._note_pacing(rescued=paced and not self._paced)
                if reply.name == "ERR":
                    detail = f" ({','.join(reply.fields)})" if reply.fields else ""
                    raise ResiCommandError(f"The gateway rejected {command}{detail}")
                return reply
        await self._disconnect()
        raise ResiConnectionError(
            f"No reply from {self.host}:{self.port} to {command}"
        ) from error

    async def _exchange(self, command: str, expect: str, paced: bool) -> Reply:
        assert self._reader is not None and self._writer is not None
        if paced:
            # Timing used by version 1: wake the gateway up, discard whatever
            # is pending, then send the terminator separately.
            self._writer.write(b"\r\r\r\r")
            await self._drain_input(0.2)
            self._writer.write(command.encode("ascii"))
            await asyncio.sleep(0.2)
            self._writer.write(b"\r")
        else:
            self._writer.write(command.encode("ascii") + b"\r")
        await self._writer.drain()
        while True:
            line = (await self._reader.readuntil(b"\r")).decode("ascii", "replace")
            reply = parse_reply(line)
            if reply and reply.name in (expect, "ERR"):
                _LOGGER.debug("%s -> %s", command, line.strip())
                return reply
            if line.strip():
                _LOGGER.debug("Ignoring %r while waiting for %s", line, expect)

    async def _drain_input(self, quiet: float) -> None:
        """Discard input until the line has been quiet for a while."""
        assert self._reader is not None
        with suppress(TimeoutError):
            while True:
                async with asyncio.timeout(quiet):
                    if not await self._reader.read(4096):
                        raise EOFError("connection closed by the gateway")

    def _note_pacing(self, *, rescued: bool) -> None:
        """Switch to the slow timing for good if this gateway needs it."""
        self._paced_rescues = self._paced_rescues + 1 if rescued else 0
        if self._paced_rescues >= PACED_THRESHOLD and not self._paced:
            self._paced = True
            _LOGGER.warning(
                "Gateway %s:%s only replies to slow requests; using the slower"
                " timing from now on",
                self.host,
                self.port,
            )

    async def _ensure_connected(self) -> None:
        if self._writer is not None:
            assert self._reader is not None
            if not self._reader.at_eof() and not self._writer.is_closing():
                return
            await self._disconnect()
        if self._closed:
            raise ResiConnectionError("The connection has been closed")
        try:
            async with asyncio.timeout(self._timeout):
                self._reader, self._writer = await asyncio.open_connection(
                    self.host, self.port
                )
        except (OSError, TimeoutError) as err:
            self._retry_at = asyncio.get_running_loop().time() + RECONNECT_BACKOFF
            raise ResiConnectionError(
                f"Cannot connect to {self.host}:{self.port}: {err or 'timeout'}"
            ) from err
        _LOGGER.debug("Connected to %s:%s", self.host, self.port)

    async def _disconnect(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(1):
                    await writer.wait_closed()
