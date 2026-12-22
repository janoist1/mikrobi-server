"""One child, one link, one lease. The stream is real, the process is a double."""

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio

from mikrobi.runtime_workers.link import LinkedWork, Pipe, open_link
from mikrobi.runtime_workers.pool import LinkedLease, Workers
from mikrobi.sessions.core.ports import Effect, Fence
from mikrobi.sessions.core.session import WorkerTimeout
from tests.harness.clock import Clock, settle
from tests.sv_006.test_boundaries import LoadedClock
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_052.test_link import Endless, Resetting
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
        self.link.close() if status else self.link.finish()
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
        child.end.sendall(b"xy")  # Half a result. No ending may deliver it.
        await settle()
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
            await clock.advance(39_999 + LoadedClock.lag)
            assert lease.link._sock
            await clock.advance(1)
            assert lease.link._sock is None and clock.now == 60_000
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
        assert lease and lease.link._sock
        lease.link._sock.send(b"key of turn 1")  # Taken by the kernel before dispatch.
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
            lease = pool.bind_linked(session).try_acquire(turn, 500_000, serve)
            assert lease
            lease.cancel(100_000)  # Before its first step, so the child never started.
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
                left = len(tail) - (6 if i % 2 else 0)
                assert await lease.link.receive(left - 1) == tail[-left:-1]
                assert session.peer_cancel(turn, "ack")
                assert await lease.link.receive(1) == b""  # The turn took the rest with it.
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
        assert not pool.bind(session).try_acquire(turn, 500_000, None)  # type: ignore[arg-type]
        assert pool.usage == (0, 0)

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
        assert not today.bind_linked(session).try_acquire(turn, 500_000, None)  # type: ignore[arg-type]
        lease = today.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease and not isinstance(lease, LinkedLease)
        assert warmed.usage == (0, 0)


@pytest.mark.parametrize("ending", ["retire", "peer cancel", "close"])
async def test_last_words_end_with_the_fence(children: list[Linked], ending: str) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        lease = pool.bind_linked(session).try_acquire(stream, 500_000, serve)
        assert lease
        await settle()
        children[0].end.sendall(b"answer")
        children[0].status = 0
        children[0].exited.set()
        await lease.join()
        assert await lease.link.receive(2) == b"an"
        endings: dict[str, Callable[[], object]] = {
            "retire": lambda: session.retire(stream),
            "peer cancel": lambda: session.peer_cancel(turn, "ack"),
            "close": session.close,
        }
        pending = asyncio.create_task(lease.link.receive(4))
        await asyncio.sleep(0)  # The receive has begun, and still sees the fence.
        endings[ending]()
        assert await pending == b"" and await lease.link.receive(4) == b""


async def test_reset_before_the_exit_is_no_failure(children: list[Linked]) -> None:
    """A child may succeed without reading everything. On Linux its end is then a reset."""
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind_linked(session).try_acquire(turn, 500_000, serve)
        assert lease and lease.link._sock
        await settle()
        lease.link._sock = Resetting(lease.link._sock)  # type: ignore[assignment]
        children[0].end.sendall(b"partial")
        assert await lease.link.receive(7) == b"partial"
        children[0].end.sendall(b"final")
        children[0].end.close()
        children[0].status = 0
        children[0].exited.set()
        await lease.join()
        assert session.live(turn) and await lease.link.receive(5) == b"final"
        assert await lease.link.receive(5) == b""


async def test_late_success_leaves_nothing(children: list[Linked]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind_linked(session).try_acquire(turn, 100_000, serve)
        assert lease
        await settle()
        children[0].end.sendall(b"answer")
        children[0].status = 0
        clock.now = 100_000  # The loop was away, so exit and expiry are due together.
        children[0].exited.set()
        for _ in range(10):
            await asyncio.sleep(0)
            if session.local_deadline_us is not None:
                break
        assert lease._error is WorkerTimeout and not lease.link._unread  # In the same step.
        assert await lease.link.receive(6) == b""


async def test_refused_spawn_returns_the_untouched_child(children: list[Linked]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        port = pool.bind_linked(session)
        turn = session.start(1, waiting, "stop")
        assert not port.try_acquire(turn, 500_000, serve)  # Turn work does not run yet.
        assert pool.usage == (0, 0) and not children[0].actions
        await settle()
        lease = port.try_acquire(turn, 500_000, serve)
        assert lease and lease.link is children[0].link and len(children) == 1


@pytest.mark.parametrize("call", ["peer cancel", "retire", "lease"])
async def test_endings_run_while_a_child_floods(children: list[Linked], call: str) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    loop = asyncio.get_running_loop()
    async with Workers(clock, linked=serve, warm=load) as pool, session.open(), reaping(children):
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        lease = pool.bind_linked(session).try_acquire(stream, 500_000, serve)
        assert lease and lease.link._sock
        lease.link._sock.close()
        peer = Endless()
        lease.link._sock = peer  # type: ignore[assignment]

        async def read(fence: Fence) -> None:
            while await lease.link.receive(5):
                pass

        assert session.spawn(stream, read)
        await asyncio.sleep(0)
        endings: dict[str, Callable[[], object]] = {
            "peer cancel": lambda: session.peer_cancel(turn, "ack"),
            "retire": lambda: session.retire(stream),
            "lease": lambda: lease.cancel(100_000),
        }
        loop.call_soon(loop.call_soon, loop.call_soon, endings[call])
        for _ in range(10):
            await asyncio.sleep(0)
        assert lease.link._sock is None and 0 < len(peer.steps) < 10
        children[0].exited.set()
        await settle()
        assert pool.usage == (0, 0)


class Later:
    """The clock of a session that began when the pool's clock already ran."""

    def __init__(self, clock: Clock) -> None:
        self._clock, self._origin = clock, clock.now

    @property
    def now(self) -> int:
        return self._clock.now - self._origin

    async def delay(self, us: int) -> None:
        await self._clock.delay(us)


@pytest.mark.parametrize("shared", [True, False])
async def test_deadlines_are_times_of_the_session(children: list[Linked], shared: bool) -> None:
    """Read on the pool's clock they lie in the past: no lease, and every abort would be late."""
    clock, peer = Clock(), Peer()
    await clock.advance(3_600_000_000)
    own = Later(clock)
    session = make(peer, own)  # type: ignore[arg-type]
    async with Workers(clock, linked=serve, warm=load) as pool, reaping(children), session.open():
        fence = session.start(1, waiting, "failed")
        await settle()
        port = pool.bind_linked(session, own if shared else None)
        lease = port.try_acquire(fence, own.now + 1_000_000, serve)
        assert (lease is not None) is shared
        if lease is None:
            return
        await settle()
        session.peer_cancel(fence, "cancelled")
        await clock.advance(30_000)
        children[0].exited.set()
        await settle()
        assert peer.sent == ["cancelled"] and peer.closed == []
