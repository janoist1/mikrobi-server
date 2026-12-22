"""SV-052 worker wait, callback and capacity boundaries under independent delays."""

import asyncio
from collections.abc import Callable

import pytest

from mikrobi.runtime_workers.pool import Lease, Workers
from mikrobi.sessions.core.ports import Effect, Fence
from tests.harness.clock import Clock, settle
from tests.sv_006.test_boundaries import LoadedClock
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_052.test_workers import Stuck, blocking

pytestmark = pytest.mark.asyncio


@pytest.fixture
def child(monkeypatch: pytest.MonkeyPatch) -> Stuck:
    first = Stuck()
    available = [first]

    async def warm(effect: Effect) -> Stuck:
        return available.pop() if available else Stuck()

    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
    return first


async def test_fence_includes_loaded_process_notification(
    child: Stuck, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = LoadedClock()
    loop = asyncio.get_running_loop()
    session = make(Peer(), clock)

    def charge(passes: int) -> None:
        clock.now += 10_000
        if passes > 1:
            loop.call_soon(charge, passes - 1)

    def notify() -> None:
        child.actions.append("kill")
        loop.call_soon(charge, 10)
        # Three passes for transport, pipe closure and process notification.
        loop.call_soon(loop.call_soon, loop.call_soon, child.exited.set)

    monkeypatch.setattr(child, "kill", notify)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert session.peer_cancel(turn, "ack")
        dispatched = child.actions.copy()
        clock.now += 20_000  # One late wake before notification can enter the loop.
        await clock.advance(200_000)
        stopped = session.trace.markers["server_abort_local_work_stopped"]
        assert stopped is not None and stopped <= 100_001
        assert dispatched == ["start", "terminate", "kill"]
        assert child.actions[-1] == "wait"


def hold_executor(patch: pytest.MonkeyPatch) -> Callable[[], None]:
    loop = asyncio.get_running_loop()
    drain: asyncio.Future[None] = loop.create_future()
    queued: list[Effect] = []

    def queue(executor: object, callback: Effect) -> asyncio.Future[None]:
        queued.append(callback)
        return drain

    def complete() -> None:
        queued.pop()()
        drain.set_result(None)

    patch.setattr(loop, "run_in_executor", queue)
    return complete


async def test_withdraw_before_thread_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    complete = hold_executor(monkeypatch)
    calls: list[int] = []

    def work() -> None:
        calls.append(1)

    async with Workers(clock, short_slots=1) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        port = pool.bind(session, short=(work,))
        lease = port.try_acquire(turn, 500_000, work)
        assert lease
        waiter = asyncio.create_task(lease.join())
        await settle()
        assert session.peer_cancel(turn, "ack")
        await settle()
        trace = session.trace
        try:
            assert waiter.done() and trace.markers["server_abort_local_work_stopped"] == 1
            assert await session.settled()
            other = session.start(2, waiting, "stop")
            await clock.advance(100_001)
            assert not port.try_acquire(other, 500_000, work)
            assert trace.markers["server_workers_reclaimed"] is None
        finally:
            complete()
            await settle()
        await waiter
        assert not calls and not trace.counters.get("timeouts")
        assert trace.markers["server_workers_reclaimed"] == 100_002


@pytest.mark.parametrize("local", [False, True])
async def test_bounded_interrupt_passes(local: bool) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    attempts: list[int] = []
    release = asyncio.Event()

    async def refuses(fence: Fence) -> str:
        while len(attempts) < 121 and not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                attempts.append(clock.now)
        return "end"

    async with session.open():
        turn = session.start(1, refuses, "stop")
        await settle()
        assert session.cancel(turn, "stop") if local else session.peer_cancel(turn, "ack")
        await clock.advance(100_001)
        release.set()
        await settle()
        # One cancel, a burst of 32 at 20 ms, then one each 10 ms from 30 to 100 ms.
        assert len(attempts) == 41
        assert session.trace.counters["timeouts"] == 1
        assert session.trace.markers["server_abort_local_work_stopped"] == 100_002


async def test_expiry_with_unverified_exit(child: Stuck) -> None:
    clock = LoadedClock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 77_000, blocking)
        assert lease
        waiter = asyncio.create_task(lease.join())
        await settle()
        observed = child.exited
        child.exited = asyncio.Event()
        await clock.advance(77_000)
        try:
            assert not session.live(turn) and waiter.done()
            with pytest.raises(TimeoutError):
                await waiter
            assert child.actions == ["start", "terminate", "kill"]
            assert pool.usage == (0, 1)
            assert session.trace.markers["server_abort_local_work_stopped"] is None
        finally:
            observed.set()
            await settle()
        assert pool.usage == (0, 0)
        assert session.trace.markers["server_abort_local_work_stopped"] == 77_001


async def test_success_drains_accepted_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    peer = Peer()
    session = make(peer, clock)
    complete = hold_executor(monkeypatch)
    delivered: list[int] = []
    accepted: list[bool] = []
    leases: list[Lease] = []

    def work() -> None:
        for i in range(28):

            def deliver(value: int = i) -> None:
                delivered.append(value)

            accepted.append(leases[0].post(deliver))

    async def turn_work(fence: Fence) -> str:
        lease = pool.bind(session, short=(work,)).try_acquire(fence, 500_000, work)
        assert lease
        leases.append(lease)
        await lease.join()
        return str(len(delivered))

    async with Workers(clock) as pool, session.open():
        session.start(1, turn_work, "stop")
        await settle()
        complete()
        await settle()
        assert accepted == [True] * 28
        assert delivered == list(range(28))
        assert peer.sent == ["28"] and not leases[0].post(lambda: None)


@pytest.mark.parametrize("fail", [False, True])
async def test_reclamation_waits_for_replacement(
    child: Stuck, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    ready = asyncio.Event()

    async def warm(effect: Effect) -> Stuck:
        await ready.wait()
        if fail:
            raise OSError
        return Stuck()

    async with Workers(clock, blocking=blocking) as pool, session.open():
        monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
        turn = session.start(1, waiting, "stop")
        await settle()
        port = pool.bind(session)
        assert port.try_acquire(turn, 500_000, blocking)
        await settle()
        trace = session.trace
        assert session.peer_cancel(turn, "ack")
        await clock.advance(20_000)
        try:
            assert await session.settled()
            other = session.start(2, waiting, "stop")
            await settle()
            assert not port.try_acquire(other, 500_000, blocking)
            assert trace.markers["server_workers_reclaimed"] is None
        finally:
            ready.set()
            await settle()
        assert trace.markers["server_workers_reclaimed"] == (None if fail else 20_001)
        assert "server_workers_reclaimed" not in session.trace.markers
        lease = port.try_acquire(other, 500_000, blocking)
        assert bool(lease) is not fail
        assert session.peer_cancel(other, "ack")
        await clock.advance(10_000)


@pytest.mark.parametrize("retire", [True, False])
async def test_callback_purge_during_successful_drain(
    monkeypatch: pytest.MonkeyPatch, retire: bool
) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    complete = hold_executor(monkeypatch)
    delivered: list[int] = []

    def boundary() -> None:
        delivered.append(1)
        if retire:
            assert session.retire(stream)
        else:
            assert session.peer_cancel(turn, "ack")

    def work() -> None:
        assert lease
        assert lease.post(lambda: delivered.append(0))
        assert lease.post(boundary)
        assert lease.post(lambda: delivered.append(2))

    async with Workers(clock) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        lease = pool.bind(session, short=(work,)).try_acquire(stream, 500_000, work)
        assert lease
        await settle()
        complete()
        await settle()
        assert delivered == [0, 1] and pool.usage == (0, 0)
        assert session.live(turn) is retire
        assert session.trace.counters["stale_effects"] == 1


async def test_tighter_limit_bounds_unverified_wait(child: Stuck) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease
        waiter = asyncio.create_task(lease.join())
        await settle()
        observed = child.exited
        child.exited = asyncio.Event()
        lease.cancel(100_000)
        lease.cancel(5_000)
        await clock.advance(5_000)
        try:
            assert waiter.done() and pool.usage == (0, 1)
            with pytest.raises(TimeoutError):
                await waiter
        finally:
            observed.set()
            await settle()
        assert child.actions == ["start", "terminate", "kill", "wait"]
        assert pool.usage == (0, 0)


async def test_expired_dispatch_is_never_started(child: Stuck) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 77_000, blocking)
        assert lease
        clock.now = 17_000  # All remaining time belongs to expiry and wake lag.
        await settle()
        assert not child.actions
        with pytest.raises(TimeoutError):
            await lease.join()


async def test_real_thread_order_before_terminal() -> None:
    class AcknowledgingPeer(Peer):
        async def send(
            self, frame: str | bytes, allowed: Callable[[], bool], committed: Effect
        ) -> None:
            await super().send(frame, allowed, committed)
            self.incoming.put_nowait("committed")

    clock, peer = Clock(), AcknowledgingPeer()
    session = make(peer, clock)
    accepted: list[bool] = []
    delivered: list[int] = []

    async def turn_work(fence: Fence) -> str:
        def work() -> None:
            for i in range(16):

                def deliver(value: int = i) -> None:
                    delivered.append(value)

                assert lease
                accepted.append(lease.post(deliver))

        lease = pool.bind(session, short=(work,)).try_acquire(fence, 500_000, work)
        assert lease
        return "end"  # Only the session's lease child holds the terminal back.

    async with Workers(clock) as pool, session.open():
        for number in range(1, 31):
            session.start(number, turn_work, "stop")
            assert await session.receive() == "committed"
            assert len(delivered) == number * 16
            assert await session.settled()
    assert accepted == [True] * 480 and delivered == list(range(16)) * 30
    assert peer.sent == ["end"] * 30


@pytest.mark.parametrize("observed_us", [100_000, 100_001])
async def test_exit_races_cancel_alarm(child: Stuck, observed_us: int) -> None:
    clock = LoadedClock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease
        await settle()
        lease.cancel(100_000)
        await settle()
        # The exit callback runs first on a late wake. Use its observation
        # time even when the cancellation alarm is still in the timer heap.
        clock.now = observed_us
        child.exited.set()
        await settle()
        if observed_us == 100_000:
            await lease.join()
            assert session.live(turn)
        else:
            with pytest.raises(TimeoutError):
                await lease.join()
            assert session.trace.counters["timeouts"] == 1
            assert not session.live(turn)
        assert pool.usage == (0, 0)
