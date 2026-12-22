"""One child, one link, one lease. The stream is real, the process is a double."""

import asyncio
import os
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio

from mikrobi.runtime_workers.link import LinkedWork, Pipe, open_link
from mikrobi.runtime_workers.pool import LinkedLease, Workers
from mikrobi.sessions.core.ports import Effect, Fence
from tests.harness.clock import Clock, settle
from tests.sv_006.test_boundaries import LoadedClock
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_052.test_workers import Stuck, blocking

pytestmark = pytest.mark.asyncio


def serve(pipe: Pipe) -> None:
    raise AssertionError("linked work ran in the parent")


def load() -> object:
    raise AssertionError("the warm hook ran in the parent")


class Linked(Stuck):
    """The test plays the child on the other end. Like the real one, reaping frees the link."""

    def __init__(self) -> None:
        super().__init__()
        self.link, self.end = open_link()
        self.end.setblocking(False)

    async def wait(self) -> int:
        status = await super().wait()
        assert self.link
        self.link.finish()
        return status

    def heard(self) -> bytes | None:
        """What arrived, or None after the end of the stream."""
        try:
            return self.end.recv(1_024) or None
        except BlockingIOError:
            return b""


@pytest_asyncio.fixture
async def children(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[list[Linked]]:
    warmed: list[Linked] = []

    async def warm(work: LinkedWork, hook: object, *, linked: bool) -> Linked:
        assert (work, hook, linked) == (serve, load, True)
        warmed.append(Linked())
        return warmed[-1]

    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
    yield warmed
    for child in warmed:
        child.end.close()


@asynccontextmanager
async def reaping(children: list[Linked]) -> AsyncIterator[None]:
    """A failed assertion must not leave the pool waiting for a child."""
    try:
        yield
    finally:
        for child in children:
            child.exited.set()


@pytest.mark.parametrize(
    "ending", ["peer cancel", "local cancel", "close", "lease", "retire", "expiry", "crash"]
)
async def test_every_ending_closes_the_link(children: list[Linked], ending: str) -> None:
    clock = LoadedClock()
    session = make(Peer(), clock)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        lease = pool.bind_linked(session).try_acquire(stream, 100_000, serve)
        assert lease
        await lease.link.send(b"key")
        receiving = asyncio.create_task(lease.link.receive(4))
        sending = asyncio.create_task(lease.link.send(bytes(1 << 21)))
        await settle()
        child = children[0]
        assert child.heard() is not None and not receiving.done() and not sending.done()
        endings: dict[str, Callable[[], object]] = {
            "peer cancel": lambda: session.peer_cancel(turn, "ack"),
            "local cancel": lambda: session.cancel(turn, "stop"),
            "close": session.close,
            "lease": lambda: lease.cancel(100_000),
            "retire": lambda: session.retire(stream),
            "crash": child.exited.set,
        }
        if ending in endings:
            endings[ending]()
            if ending == "crash":
                await settle()
            assert lease.link._sock is None  # In the same step.
        else:
            await clock.advance(59_999 + LoadedClock.lag)
            assert lease.link._sock
            await clock.advance(1)
            assert lease.link._sock is None and clock.now == 80_000
        while child.heard():
            pass
        assert child.heard() is None
        await settle()
        assert await receiving == b"" and isinstance(sending.exception(), OSError)
        child.exited.set()
        await settle()
        assert pool.usage == (0, 0) and len(children) == 2


async def test_unused_child_with_a_link_is_never_leased_again(children: list[Linked]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        port = pool.bind_linked(session)
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = port.try_acquire(turn, 500_000, serve)
        assert lease
        await lease.link.send(b"key of turn 1")  # Taken by the kernel before dispatch.
        children[0].kill = lambda: children[0].actions.append("kill")  # type: ignore[method-assign]
        assert session.peer_cancel(turn, "ack")
        await settle()
        assert await session.settled() and children[0].actions == ["kill"]
        trace = session.trace
        assert trace.markers["server_workers_reclaimed"] is None and len(children) == 1
        turn = session.start(2, waiting, "stop")
        await settle()
        assert not port.try_acquire(turn, 500_000, serve)
        children[0].exited.set()
        await settle()
        assert trace.markers["server_workers_reclaimed"] == 1 and len(children) == 2
        second = port.try_acquire(turn, 500_000, serve)
        assert second and second.link is children[1].link
        assert children[1].heard() == b""
        with pytest.raises(OSError):
            await lease.link.send(b"late")
        assert children[1].heard() == b""


async def test_shutdown_reaps_an_unused_child(children: list[Linked]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    idle = len(os.listdir("/dev/fd"))
    async with session.open():
        async with Workers(clock, linked=serve, warm=load) as pool:
            turn = session.start(1, waiting, "stop")
            await settle()
            assert pool.bind_linked(session).try_acquire(turn, 500_000, serve)
        assert len(children) == 1 and children[0].actions == ["kill", "wait"]
        children[0].end.close()
        assert len(os.listdir("/dev/fd")) == idle


async def test_turns_never_share_a_link(children: list[Linked]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        idle = len(os.listdir("/dev/fd"))
        for i in range(100):
            turn = session.start(i + 1, waiting, "stop")
            await settle()
            lease = pool.bind_linked(session).try_acquire(turn, clock.now + 500_000, serve)
            assert lease and lease.link is children[i].link
            await settle()
            children[i].end.sendall(b"answer %d" % i)
            await lease.link.send(b"question %d" % i)
            assert children[i].heard() == b"question %d" % i
            if i % 2:
                assert await lease.link.receive(6) == b"answer"
            children[i].exited.set()
            children[i].status = 0
            if i % 4 < 2:
                assert session.peer_cancel(turn, "ack")
                assert await lease.link.receive(99) == b""
            else:
                await lease.join()
                tail = b"answer %d" % i
                assert await lease.link.receive(99) == (tail[6:] if i % 2 else tail)
                assert session.peer_cancel(turn, "ack")
            await settle()
            assert await session.settled()
            children[i].end.close()
            assert len(os.listdir("/dev/fd")) == idle and clock.pending == 0


async def test_lanes_do_not_mix(children: list[Linked], monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    for wrong in ({"blocking": blocking, "linked": serve}, {"warm": load}):
        with pytest.raises(ValueError, match="one contained worker"):
            Workers(clock, **wrong)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        turn = session.start(1, waiting, "stop")
        await settle()
        assert not pool.bind(session).try_acquire(turn, 500_000, serve)  # type: ignore[arg-type]
        assert not pool.bind_linked(session).try_acquire(turn, 500_000, blocking)  # type: ignore[arg-type]
        assert not pool.bind_linked(session).try_acquire(Fence(turn.epoch, 1), 500_000, serve)

    async def plain(work: Effect, hook: object = None) -> Stuck:
        hooks.append(hook)
        return Stuck()

    hooks: list[object] = []
    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", plain)
    session = make(Peer(), clock)
    async with (
        Workers(clock, blocking=blocking) as today,
        Workers(clock, blocking=blocking, warm=load) as warmed,
        session.open(),
    ):
        turn = session.start(1, waiting, "stop")
        await settle()
        assert hooks == [None, load]
        assert not today.bind_linked(session).try_acquire(turn, 500_000, blocking)  # type: ignore[arg-type]
        lease = today.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease and not isinstance(lease, LinkedLease)
        assert warmed.usage == (0, 0)


def test_child_end_is_a_plain_pipe() -> None:
    """The protocol the reviewed work is written against."""
    ours, theirs = socket.socketpair()
    with ours, theirs:
        pipe: Pipe = theirs
        pipe.sendall(b"x")
        assert ours.recv(1) == b"x"
