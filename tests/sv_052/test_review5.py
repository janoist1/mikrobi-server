"""One reclamation marker per aborted turn, and expiry as seen by the joining code."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from mikrobi.runtime_workers.pool import Lease, Workers
from mikrobi.sessions.core.ports import Effect, Fence
from tests.harness.clock import Clock, settle
from tests.sv_006.test_boundaries import LoadedClock
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_052.test_workers import Stuck, blocking

pytestmark = pytest.mark.asyncio
MARKER = "server_workers_reclaimed"


@asynccontextmanager
async def exiting(child: Stuck, *held: asyncio.Event) -> AsyncIterator[None]:
    """A failed assertion must not leave the pool or the session waiting."""
    try:
        yield
    finally:
        for event in (child.exited, *held):
            event.set()


@pytest.mark.parametrize("worker_us", [0, 20_000, 25_000])
async def test_marker_waits_for_turn_and_worker(delayed: Stuck, worker_us: int) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    resource = asyncio.Event()
    ends = {worker_us: [delayed.exited], 20_000: [resource]}
    if worker_us == 20_000:
        ends[worker_us] = [resource, delayed.exited]

    async def work(turn: Fence) -> str:
        try:
            return await waiting(turn)
        finally:
            await resource.wait()  # Turn-owned, released in one legal cleanup await.

    guard = exiting(delayed, resource)
    async with Workers(clock, blocking=blocking) as pool, session.open(), guard:
        turn = session.start(1, work, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert session.peer_cancel(turn, "ack")
        for at in sorted(ends):
            await clock.advance(at - clock.now)
            assert session.trace.markers[MARKER] is None
            for event in ends[at]:
                event.set()
            await settle()
        assert pool.usage == (0, 0)
        assert session.trace.markers[MARKER] == max(ends) + 1


@pytest.mark.parametrize("outcome", ["restored", "failed", "failed before abort", "closed"])
async def test_pending_replacement_is_applicable_at_abort(
    delayed: Stuck, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    ready = asyncio.Event()

    async def warm(effect: Effect) -> Stuck:
        await ready.wait()
        if outcome.startswith("failed"):
            raise OSError
        return Stuck()

    async with session.open():
        async with Workers(clock, blocking=blocking) as pool, exiting(delayed, ready):
            monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
            turn = session.start(1, waiting, "stop")
            await settle()
            lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
            assert lease
            await settle()
            delayed.status = 0
            delayed.exited.set()
            await lease.join()
            await settle()
            assert session.live(turn) and pool.usage == (0, 0)
            if outcome == "failed before abort":
                ready.set()
                await settle()
            assert MARKER not in session.trace.markers
            assert session.peer_cancel(turn, "ack")
            await clock.advance(7)
            assert session.trace.markers[MARKER] is None
            if outcome != "closed":  # Then the replacement warms up into a closing pool.
                ready.set()
                await settle()
        assert session.trace.markers[MARKER] == (8 if outcome == "restored" else None)


async def test_restored_slot_is_inapplicable_to_a_later_abort(delayed: Stuck) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        delayed.status = 0
        delayed.exited.set()
        await settle()
        assert session.peer_cancel(turn, "ack")
        await settle()
        assert MARKER not in session.trace.markers


@pytest.mark.parametrize("where", ["main", "child", "gathered"])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_expiry_reaches_the_joining_turn(delayed: Stuck, where: str, cancelled: bool) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    seen: list[str] = []

    async def join(lease: Lease) -> None:
        try:
            await (asyncio.gather(lease.join()) if where == "gathered" else lease.join())
        except TimeoutError:
            seen.append("timeout")
            assert not session.live(turn)  # Fenced before the joiner learns of it.
            await asyncio.sleep(0)  # The request was consumed. Cleanup keeps its budget.
            seen.append("cleaned")
            raise

    async def work(turn: Fence) -> str:
        lease = pool.bind(session).try_acquire(turn, 100_000, blocking)
        assert lease
        if cancelled:
            await asyncio.sleep(0)  # Let the session child start the work.
            lease.cancel(100_000)
        if where != "child":
            await join(lease)
        else:
            assert session.spawn(turn, lambda _: join(lease))
        return await waiting(turn)

    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, work, "stop")
        await clock.advance(60_000)
        assert seen == ["timeout", "cleaned"]
        assert peer.sent == ["stop"] and pool.usage == (0, 1)
        assert delayed.actions == ["start", "terminate", "kill"]
        delayed.exited.set()
        await settle()
        assert session.trace.markers["server_abort_local_work_stopped"] == 60_001
        assert session.acknowledge(turn) and await session.settled()


@pytest.mark.parametrize("order", ["before", "after", "after retirement", "other cause"])
async def test_unrelated_cancellation_of_a_joiner_survives(delayed: Stuck, order: str) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    joiners: list[asyncio.Task[object]] = []
    seen: list[str] = []

    async def join(lease: Lease) -> None:
        task = asyncio.current_task()
        assert task
        joiners.append(task)
        try:
            await lease.join()
        except TimeoutError:
            seen.append("timeout")
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise

    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        lease = pool.bind(session).try_acquire(stream, 500_000, blocking)
        assert lease and session.spawn(turn, lambda _: join(lease))
        await settle()
        if order == "after retirement":
            assert session.retire(stream)
        if order == "before":
            joiners[0].cancel()
        # Expiry and the other request must meet in one loop step.
        if order == "other cause":
            assert session.peer_cancel(turn, "ack")
        else:
            lease._timeout()
            assert session.live(turn) is (order == "after retirement")
        if order.startswith("after"):
            joiners[0].cancel()
        delayed.exited.set()
        await settle()
        assert seen == ["cancelled"]


class ChargedClock(LoadedClock):
    """Every timer wakes 20 ms late behind 10 ms of ready work, and each pass costs 10 ms."""

    def _charge(self) -> None:
        self.now += 10_000

    async def delay(self, us: int) -> None:
        await super().delay(us)
        self._charge()
        asyncio.get_running_loop().call_soon(self._charge)


@pytest.mark.parametrize("limits", [(), (100_000,), (100_000, 90_000)])
async def test_wait_ends_inside_its_limit_with_all_delays(
    delayed: Stuck, limits: tuple[int, ...]
) -> None:
    clock = ChargedClock()
    session = make(Peer(), clock)
    ended: list[int] = []

    async def work(turn: Fence) -> str:
        lease = pool.bind(session).try_acquire(turn, 100_000 if not limits else 500_000, blocking)
        assert lease
        await asyncio.sleep(0)
        for limit in limits:
            lease.cancel(limit)
        try:
            await lease.join()
        finally:
            ended.append(clock.now)
        return "end"

    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        session.start(1, work, "stop")
        await clock.advance(200_000)
        assert ended == [limits[-1] if limits else 100_000]
        delayed.exited.set()
        await settle()
