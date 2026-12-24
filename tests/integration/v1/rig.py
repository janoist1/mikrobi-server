"""The whole server behind real loopback TLS, on virtual time.

Only the clock and the providers are doubles. Virtual time stands still while a byte is on
its way, so a slow machine changes no result. WALL_S only ends a test that hangs.
"""

import asyncio
import ssl
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import pytest

from addon.v1 import connection
from addon.v1.connection import Connection
from addon.v1.house import House
from addon.v1.link import Link
from addon.v1.listener import Listener, listening
from addon.v1.providers import SETS, Open
from tests.harness.clock import Clock, settle
from tests.integration.v1.robot import Robot
from tests.pr_030.private import until

type Tls = tuple[ssl.SSLContext, ssl.SSLContext]
MS, SECOND = 1_000, 1_000_000
WALL_S = 15
SPOKEN_MS = 600


class Meter:
    """Counts what the server writes behind the 101."""

    def __init__(self, transport: Any) -> None:
        self._transport = transport
        self.written = 0

    def write(self, data: bytes) -> None:
        if not data.startswith(b"HTTP/1.1 101"):
            self.written += len(data)
        self._transport.write(data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._transport, name)


class Metered(Link):
    """The link of the server, with the counts that tell when the cable is empty."""

    every: "dict[int, Metered]" = {}

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.meter = Meter(self._transport)
        self._transport: Any = self.meter
        self.taken = 0
        self.gone = False
        self.every[self.meter.get_extra_info("peername")[1]] = self

    def data_received(self, data: bytes) -> None:
        self.taken += len(data)
        super().data_received(data)

    def connection_lost(self, error: Exception | None) -> None:
        self.gone = True
        super().connection_lost(error)

    def carries(self, robot: Robot) -> bool:
        """Something is on its way between these two."""
        socket = robot.socket
        up = socket.sent != self.taken and not self._held
        if socket.paused:  # This robot does not read, so it sees neither data nor an end.
            return up and not self.gone
        if self.gone or socket.lost.is_set():
            return not (self.gone and socket.lost.is_set())
        closing = self.meter.is_closing() or socket.transport.is_closing()
        return closing or up or self.meter.written != socket.seen


class Lab:
    def __init__(self, listener: Listener, house: House, clock: Clock, tls: ssl.SSLContext) -> None:
        self.listener, self.house, self.clock, self.tls = listener, house, clock, tls
        self.robots: list[Robot] = []
        self._playing: list[asyncio.Task[None]] = []

    def robot(self, index: int = 0) -> Robot:
        robot = Robot(self.listener.authority, self.house.robots[index].secret, self.tls)
        self.robots.append(robot)
        self._playing.append(asyncio.create_task(self._play(robot)))
        return robot

    async def _play(self, robot: Robot) -> None:
        tick = 0
        while True:
            await self.clock.delay(20 * MS)
            tick += 1
            robot.render(report=tick % 10 == 0)

    @contextmanager
    def silence(self) -> Iterator[None]:
        """Pre: nothing plays. The clocks of the loudspeakers stand still, because their 50 steps a
        second are most of the real time that a long wait takes."""
        for task in self._playing:
            task.cancel()
        yield
        self._playing = [asyncio.create_task(self._play(robot)) for robot in self.robots]

    def _io(self) -> Any:
        for robot in self.robots:
            if robot.socket.transport is None or robot.socket.status != 101:
                continue
            name = robot.socket.transport.get_extra_info("sockname")
            link = Metered.every.get(name[1]) if name else None
            if link is not None and link.carries(robot):
                return asyncio.sleep(0.000_2)
        return None

    async def run(self, us: int) -> None:
        """Let this much time pass."""
        await self.clock.pump(lambda: False, self.clock.now + us, self._io)

    async def rest(self) -> None:
        """Deliver everything that is on its way. No time passes."""
        await self.run(0)

    async def until(self, done: Callable[[], bool], us: int = 30 * SECOND) -> None:
        limit = self.clock.now + us
        await self.clock.pump(lambda: done() or self.clock.now > limit, None, self._io)
        assert done(), "it did not happen in time"

    def link(self, robot: Robot) -> Metered:
        return Metered.every[robot.socket.transport.get_extra_info("sockname")[1]]

    def served(self, robot: Robot) -> Connection:
        """The server's side of this robot."""
        link = self.link(robot)
        return next(c for c in self.listener.connections if c.link is link)

    async def connect(self, robot: Robot, *, resume: bool = False, **hello: Any) -> str:
        """The resume state of the new session."""
        assert await robot.dial() == 101
        robot.hello(resume=resume, **hello)
        await self.until(lambda: robot.device.state == "open")
        return str(robot.last("hello_ack")["resume_state"])

    async def say(self, robot: Robot, ms: int = SPOKEN_MS, *, voiced: bool = True) -> None:
        """Upload in real time until the server closes."""
        for _ in range(ms // 20):
            if not robot.speak(voiced=voiced):
                return
            await self.run(20 * MS)

    async def ask(self, robot: Robot, mode: str = "auto", *, reserved: bool = False) -> None:
        """One question up to the end of its upload."""
        if reserved:
            robot.wake(greeting=False)
            await self.rest()
        robot.listen(mode)
        await self.say(robot)
        if mode == "manual":
            robot.stop()
            await self.rest()
        else:
            await self.say(robot, 4_000, voiced=False)
        assert robot.device.streams["up"] is None, "still listening"

    async def finish(self, robot: Robot) -> None:
        """The reply up to turn_end."""
        turn = robot.device.turn.id
        await self.until(
            lambda: robot.flow[-1] == "turn_end" and robot.last("turn_end")["turn"] == turn
        )


@asynccontextmanager
async def lab(
    tls: Tls,
    patch: pytest.MonkeyPatch,
    *,
    households: int = 2,
    devices: int = 1,
    providers: Open = SETS["doubles"],
    healthy: bool = True,
    data: Path | None = None,
    home: Path | None = None,
) -> AsyncIterator[Lab]:
    """Nothing may be left at the end: no task, no timer, no slot, no connection."""
    before = asyncio.all_tasks()
    patch.setattr(connection, "Link", Metered)
    patch.setattr(Metered, "every", {})
    client, server = tls
    clock, house = Clock(), House(households, devices)
    async with asyncio.timeout(WALL_S):
        async with listening(house, server, providers, clock, data=data, home=home) as listener:
            made = Lab(listener, house, clock, client)
            try:
                yield made
                await made.rest()
                if healthy:
                    assert all(robot.stale == [] for robot in made.robots)
                    assert listener.failures == 0
            finally:
                for task in made._playing:
                    task.cancel()
        for robot in made.robots:
            if robot.socket.transport is not None:
                robot.socket.transport.abort()
                await robot.socket.lost.wait()
        # The TLS transport of the server needs one more poll to see that its peer has gone.
        await until(lambda: all(link.gone or not link._started for link in Metered.every.values()))
        await settle()
        usage = listener.shared.access.inspect_usage().device_slots
        assert usage.used == usage.reserved == 0, "a slot was kept"
        assert not listener.connections and not listener.shared.reads.desks
        left = asyncio.all_tasks() - before
        assert not left, left
