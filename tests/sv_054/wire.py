"""Real loopback sockets on the wall-clock loop: a robot that stops reading and an HTTP provider."""

import asyncio
import ssl
from asyncio.selector_events import _SelectorTransport  # type: ignore[attr-defined]
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest
from aiohttp import TCPConnector, connector

from mikrobi.providers.cancel.qualify import Census
from mikrobi.providers.cancel.report import Report
from mikrobi.sessions.core.ports import Frame
from tests.sv_006.test_session import Peer
from tests.sv_014.test_gateway import CONFIG, TEXT
from tests.sv_014.test_teardown import HEAD
from tests.sv_054.bench import Loop, run
from tests.sv_054.scenario import Case, World

# More than the kernel buffers of both ends and the peer's stream limit take.
CLOG = bytes(16 << 20)


class Robot(Peer):
    """The Socket port over TCP. A frame is committed once the transport has room for it."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        super().__init__()
        self._reader, self._writer = reader, writer
        writer.transport.set_write_buffer_limits(0)

    def clog(self) -> None:
        self._writer.write(CLOG)
        assert self._writer.transport.get_write_buffer_size()

    async def receive(self) -> Frame:
        try:
            data = await self._reader.read(1)
        except OSError:
            data = b""
        if not data:
            raise EOFError
        return data

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        await self._writer.drain()
        if not allowed():
            raise ConnectionError
        self._writer.write(frame if isinstance(frame, bytes) else frame.encode())
        self.sent.append(frame)
        committed()
        await self._writer.drain()

    def abort(self, code: int) -> None:
        self.closed.append(code)
        self._writer.transport.abort()


class WireWorld(World):
    foreign: set[asyncio.Task[Any]]

    def census(self) -> Census:
        # The far end of the provider connection runs on this loop too.
        census = super().census()
        return replace(census, work=census.work - sum(not task.done() for task in self.foreign))

    def block(self) -> None:
        if self.case.blocked:
            assert isinstance(self.peer, Robot)
            self.peer.clog()
        if self.case.blocked == "control":
            assert self.session.send(self.session.socket_fence, "health")


@asynccontextmanager
async def robot() -> AsyncIterator[Robot]:
    leave = asyncio.Event()

    async def deaf(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await leave.wait()
        writer.transport.abort()

    async with await asyncio.start_server(deaf, "127.0.0.1", 0) as server:
        reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
        try:
            yield Robot(reader, writer)
        finally:
            writer.transport.abort()
            leave.set()


@asynccontextmanager
async def provider(
    world: WireWorld,
    patch: pytest.MonkeyPatch,
    contexts: tuple[ssl.SSLContext, ssl.SSLContext] | None,
) -> AsyncIterator[list[int]]:
    """Answer with one text event and then hang. Yield when this end saw the loss."""
    seen: list[int] = []
    trail = world.trails["model"]

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        world.foreign.add(task)
        head = await reader.readuntil(b"\r\n\r\n")
        size = next(int(x[15:]) for x in head.split(b"\r\n") if x.startswith(b"Content-Length:"))
        await reader.readexactly(size)
        writer.write(HEAD + f"{len(TEXT):x}\r\n".encode() + TEXT + b"\r\n")
        try:
            await reader.read()
        except OSError:
            pass
        seen.append(world.clock.now)
        writer.transport.abort()

    async with await asyncio.start_server(
        answer, "127.0.0.1", 0, ssl=contexts and contexts[1]
    ) as server:
        address = server.sockets[0].getsockname()
        url = f"https://127.0.0.1:{address[1]}/chat"
        world.endpoint = replace(CONFIG, endpoint=url)
        if contexts:
            patch.setattr(connector, "_SSL_CONTEXT_VERIFIED", contexts[0])
        else:
            object.__setattr__(world.endpoint, "endpoint", url.replace("https", "http"))
        watch(patch, address, trail.cut, trail.release)
        dial = TCPConnector._create_connection

        async def connect(*args: Any, **kwargs: Any) -> Any:
            trail.hold()
            return await dial(*args, **kwargs)

        patch.setattr(TCPConnector, "_create_connection", connect)
        yield seen


def watch(
    patch: pytest.MonkeyPatch, address: object, cut: Callable[[], None], gone: Callable[[], None]
) -> None:
    """Observe the client's own TCP transport, below aiohttp and TLS."""
    force, lose = _SelectorTransport._force_close, _SelectorTransport._call_connection_lost

    def forced(self: Any, error: object) -> None:
        if self.get_extra_info("peername") == address:
            cut()
        force(self, error)

    def lost(self: Any, error: object) -> None:
        lose(self, error)
        if self.get_extra_info("peername") == address:
            gone()

    patch.setattr(_SelectorTransport, "_force_close", forced)
    patch.setattr(_SelectorTransport, "_call_connection_lost", lost)


def judge_wire(
    case: Case,
    *,
    contexts: tuple[ssl.SSLContext, ssl.SSLContext] | None = None,
    late_us: int,
    pass_us: int,
) -> tuple[Report, int, Loop]:
    """Return also when the provider's end saw the loss, in us from local receipt."""

    async def scenario(loop: Loop) -> tuple[Report, int]:
        async with robot() as peer:
            world = WireWorld(loop, case, patch, peer)
            world.foreign = set()
            async with provider(world, patch, contexts) as seen:
                report = await world.run()
                cut = world.trails["model"].dispatched
                assert cut is not None and report.stops[0].dispatched_us is not None
                receipt = cut - report.stops[0].dispatched_us
                return report, seen[0] - receipt

    with pytest.MonkeyPatch.context() as patch:
        (report, seen), loop = run(scenario, wall=True, late_us=late_us, pass_us=pass_us)
    return report, seen, loop
