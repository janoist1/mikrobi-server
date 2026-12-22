"""Worker cleanup, acknowledgement windows and stream ownership at their boundaries."""

import asyncio

import pytest

from mikrobi.runtime_workers.pool import Workers
from mikrobi.sessions.core.ports import Effect, Fence
from tests.harness.clock import Clock, settle
from tests.sv_006.test_boundaries import LoadedClock
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_052 import native
from tests.sv_052.test_review import hold_executor
from tests.sv_052.test_workers import Stuck, blocking

pytestmark = pytest.mark.asyncio


@pytest.fixture
def delayed(monkeypatch: pytest.MonkeyPatch) -> Stuck:
    """Deliver signals immediately and let each test choose the observed exit."""
    first = Stuck()
    available = [first]

    def kill() -> None:
        first.actions.append("kill")

    async def warm(effect: Effect) -> Stuck:
        assert effect is blocking
        return available.pop() if available else Stuck()

    monkeypatch.setattr(first, "kill", kill)
    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
    return first


@pytest.mark.parametrize("ack_us", [60_000, 999_999, 1_000_000])
async def test_worker_stop_preserves_ack_window(delayed: Stuck, ack_us: int) -> None:
    clock, peer = LoadedClock(), Peer()
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert session.cancel(turn, "stop")
        await settle()
        assert peer.sent == ["stop"]
        await clock.advance(60_000)
        delayed.exited.set()
        await settle()
        assert session.trace.markers["server_abort_local_work_stopped"] == 60_001
        assert not peer.closed and not session.trace.counters.get("timeouts")
        await clock.advance(ack_us - clock.now)
        assert session.acknowledge(turn) is (ack_us < 1_000_000)
        assert peer.closed == ([] if ack_us < 1_000_000 else [1011])


@pytest.mark.parametrize("tighten", [False, True])
async def test_cancel_alarm_includes_lag_and_join(delayed: Stuck, tighten: bool) -> None:
    clock = LoadedClock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease
        waiter = asyncio.create_task(lease.join())
        await settle()
        if tighten:
            lease.cancel(100_000)
        limit = 80_000 if tighten else 100_000
        lease.cancel(limit)
        try:
            await clock.advance(limit - 10_001)
            assert not waiter.done()
            await clock.advance(1)
            assert waiter.done() and pool.usage == (0, 1)
            with pytest.raises(TimeoutError):
                await waiter
            assert session.trace.markers["server_abort_local_work_stopped"] is None
        finally:
            delayed.exited.set()
            await settle()
        assert pool.usage == (0, 0)


async def test_retired_stream_withdraws_queued_short(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    complete = hold_executor(monkeypatch)
    calls: list[int] = []

    def work() -> None:
        calls.append(1)

    async with Workers(clock, short_slots=1) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        first = session.stream(turn, 1)
        port = pool.bind(session, short=(work,))
        lease = port.try_acquire(first, 500_000, work)
        assert lease
        await settle()
        assert session.retire(first)
        second = session.stream(turn, 2)
        assert not port.try_acquire(second, 500_000, work)
        complete()
        await settle()
        await lease.join()
        assert not calls and not peer.sent and session.live(second)
        assert pool.usage == (0, 0)


async def test_retired_stream_fault_cannot_cancel_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    complete = hold_executor(monkeypatch)

    def work() -> None:
        raise RuntimeError

    async with Workers(clock) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        first = session.stream(turn, 1)
        lease = pool.bind(session, short=(work,)).try_acquire(first, 500_000, work)
        assert lease
        await settle()
        complete()  # The worker failed. Its exit callback has not run yet.
        assert session.retire(first)
        second = session.stream(turn, 2)
        await settle()
        assert session.live(second) and not peer.sent
        assert pool.usage == (0, 0)


async def test_retired_stream_timeout_cannot_cancel_replacement(delayed: Stuck) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        first = session.stream(turn, 1)
        lease = pool.bind(session).try_acquire(first, 100_000, blocking)
        assert lease
        await settle()
        assert session.retire(first)
        second = session.stream(turn, 2)
        await clock.advance(70_000)
        try:
            assert session.live(second) and not peer.sent
            assert delayed.actions == ["start", "terminate", "kill"]
            assert pool.usage == (0, 1)
            with pytest.raises(TimeoutError):
                await lease.join()
        finally:
            delayed.exited.set()
            await settle()
        assert pool.usage == (0, 0) and session.live(second)


async def test_native_median_averages_both_middle_samples(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    samples = iter(range(100, 0, -1))

    async def measure() -> int:
        return next(samples)

    async def warm(effect: Effect) -> Stuck:
        child = Stuck()
        child.status = 0
        child.exited.set()
        return child

    monkeypatch.setattr(native, "measure", measure)
    monkeypatch.setattr(native, "prewarm", warm)
    await native.main()
    assert capsys.readouterr().out.split() == ["100", "0", "50.5", "95", "99", "100"]


@pytest.mark.parametrize("turn_scoped", [False, True])
async def test_retired_stream_joiner_cannot_fail_successor(
    delayed: Stuck, turn_scoped: bool
) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        lease = pool.bind(session).try_acquire(stream, 100_000, blocking)
        assert lease and session.spawn(turn if turn_scoped else stream, lambda _: lease.join())
        await settle()
        assert session.retire(stream)
        replacement = session.stream(turn, 2)
        await clock.advance(70_000)
        delayed.exited.set()
        await settle()
        assert session.live(replacement) and not peer.sent


@pytest.mark.parametrize("exit_us", [100_000, 100_001])
async def test_worker_stop_at_local_limit(delayed: Stuck, exit_us: int) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert session.cancel(turn, "stop")
        await clock.advance(exit_us)
        delayed.exited.set()
        await settle()
        assert session.trace.markers["server_abort_local_work_stopped"] == exit_us + 1
        assert session.acknowledge(turn) is (exit_us == 100_000)
        assert peer.closed == ([] if exit_us == 100_000 else [1011])


async def test_retired_wait_cannot_supply_a_missing_terminal(delayed: Stuck) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    entered = asyncio.Event()

    async def work(turn: Fence) -> str:
        stream = session.stream(turn, 1)
        lease = pool.bind(session).try_acquire(stream, 100_000, blocking)
        assert lease
        await entered.wait()
        assert session.retire(stream)
        await lease.join()
        return "unexpected"

    async with Workers(clock, blocking=blocking) as pool, session.open():
        session.start(1, work, "stop")
        await settle()
        entered.set()
        await clock.advance(70_000)
        assert not peer.sent
        delayed.exited.set()
        await settle()
        assert peer.sent == ["stop"]
