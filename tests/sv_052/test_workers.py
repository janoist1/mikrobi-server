"""SV-006 integration on one monotonic origin. Only the child OS boundary is simulated."""

import asyncio
from threading import Event

import pytest

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Scope, SimPrincipal
from mikrobi.runtime_workers.link import Link
from mikrobi.runtime_workers.pool import Lease, Workers
from mikrobi.sessions.core.ports import Effect, Fence, WorkerAdmission
from mikrobi.sessions.core.session import Session, WorkerFailed
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import Peer, make, waiting

pytestmark = pytest.mark.asyncio


def blocking() -> None:
    raise AssertionError("blocking job ran in the parent")


class Stuck:
    def __init__(self) -> None:
        self.actions: list[str] = []
        self.exited = asyncio.Event()
        self.status = -9
        self.fail_start = False
        self.link: Link | None = None

    def start(self) -> None:
        self.actions.append("start")
        if self.fail_start:
            raise BrokenPipeError

    async def entered(self) -> bool:
        return not self.fail_start

    def terminate(self) -> None:
        self.actions.append("terminate")

    def kill(self) -> None:
        self.actions.append("kill")
        self.exited.set()

    async def wait(self) -> int:
        await self.exited.wait()
        self.actions.append("wait")
        return self.status


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> list[Stuck]:
    warmed: list[Stuck] = []

    async def warm(effect: Effect) -> Stuck:
        assert effect is blocking
        warmed.append(Stuck())
        return warmed[-1]

    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
    return warmed


async def test_identity_deadline_and_demo(children: list[Stuck]) -> None:
    clock = Clock()
    device, demo = make(Peer(), clock), make(Peer(), clock, demo=True)
    async with Workers(clock, blocking=blocking) as pool, device.open(), demo.open():
        turn = device.start(1, waiting, "stop")
        other = demo.start(1, waiting, "stop")
        await settle()
        port: WorkerAdmission = pool.bind(device)
        assert not pool.bind(demo).try_acquire(other, 70_000, blocking)
        assert not port.try_acquire(other, 70_000, blocking)
        assert not port.try_acquire(Fence(turn.epoch, 1), 70_000, blocking)
        assert not port.try_acquire(turn, 0, blocking)
        assert not device.trace.counters.get("drops")
        assert not port.try_acquire(turn, 70_000, lambda: None)
        assert not children[0].actions
        stream = device.stream(turn, 1)
        lease = port.try_acquire(stream, 70_000, blocking)
        assert lease and device.retire(stream)
        await settle()
        await lease.join()
        assert not children[0].actions and pool.usage == (0, 0)
        assert not port.try_acquire(stream, 70_000, blocking)


async def test_no_handoff_until_wait(children: list[Stuck]) -> None:
    clock = Clock()
    a = make(Peer(), clock)
    other = Admission(SimPrincipal(Scope("p2", "d2", "s2", 1), frozenset()))
    b = Session(Peer(), clock, other, lambda handle: handle is other, 20, 512)
    async with Workers(clock, blocking=blocking) as pool, a.open(), b.open():
        f, g = a.start(1, waiting, "stop"), b.start(1, waiting, "stop")
        await settle()
        first, second = pool.bind(a), pool.bind(b)
        assert first.try_acquire(g, 50, blocking) is None
        lease = first.try_acquire(f, 500_000, blocking)
        assert lease and pool.usage == (0, 1)
        assert second.try_acquire(g, 500_000, blocking) is None
        await settle()
        child = children[0]
        observed = asyncio.Event()
        original_wait = child.exited
        assert child.actions == ["start"]
        lease.cancel(100_000)
        lease.cancel(1_000_000)
        assert child.actions == ["start", "terminate"]
        joiner = asyncio.create_task(lease.join())
        await settle()
        joiner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await joiner
        child.exited = observed  # Signal delivered, OS wait still pending.
        await clock.advance(80_000)
        assert child.actions == ["start", "terminate", "kill"] and observed.is_set()
        assert pool.usage == (0, 1) and len(children) == 1
        assert not second.try_acquire(g, 500_000, blocking)
        # The caller's 40 ms cutoff has passed, but exit still owns the slot.
        with pytest.raises(TimeoutError):
            await lease.join()
        original_wait.set()
        await settle()
        assert child.actions[-1] == "wait" and len(children) == 2
        assert second.try_acquire(g, 500_000, blocking)
        await settle()
        lease.cancel(80_000)
        assert children[1].actions == ["start"]
        children[1].status = 0
        children[1].exited.set()
        await settle()
        assert b.live(g) and pool.usage == (0, 0)


async def test_failure_and_reuse(children: list[Stuck]) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        port = pool.bind(session)
        for i in range(2):
            turn = session.start(i + 1, waiting, "stop")
            await settle()
            children[i].fail_start = not i
            lease = port.try_acquire(turn, 200_000, blocking)
            assert lease
            await settle()
            if i:
                children[i].exited.set()
            await clock.advance(10_000)
            assert children[i].actions[-1] == "wait"
            assert session.acknowledge(turn) and await session.settled()
            assert pool.usage == (0, 0)
        assert peer.sent == ["stop", "stop"]


async def test_absolute_work_expiry(children: list[Stuck]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 77_000, blocking)
        assert lease
        await clock.advance(16_999)
        assert children[0].actions == ["start"]
        await clock.advance(1)
        assert children[0].actions == ["start", "terminate", "kill", "wait"]
        with pytest.raises(TimeoutError):
            await lease.join()
        assert session.trace.counters["timeouts"] == 1 and not session.live(turn)


async def test_cancel_before_dispatch(children: list[Stuck]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        f = session.start(1, waiting, "stop")
        await settle()
        port = pool.bind(session)
        lease = port.try_acquire(f, 70_000, blocking)
        assert lease
        lease.cancel(100_000)
        await lease.join()
        lease = port.try_acquire(f, 70_000, blocking)
        assert lease and session.peer_cancel(f, "ack")
        await settle()
        await lease.join()
        assert not children[0].actions and pool.usage == (0, 0)
        assert session.trace.markers["server_workers_reclaimed"] == 1


async def test_late_wake_and_crossed_cancel(children: list[Stuck]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 1_000_000, blocking)
        assert lease
        await settle()
        assert session.cancel(turn, "stop") and session.peer_cancel(turn, "ack")
        clock.now += 75_000
        # Even if the worker exits on the next pass, this late wake must
        # already have escalated synchronously.
        asyncio.get_running_loop().call_soon(children[0].exited.set)
        await settle()
        assert children[0].actions == ["start", "terminate", "kill", "wait"]
        assert session.trace.markers["server_workers_reclaimed"] == 75_001
        assert session.trace.markers["server_abort_local_work_stopped"] == 75_001


async def full_ingress(
    clock: Clock, session: Session, turn: Fence, short: Lease, delivered: list[int]
) -> None:
    def receive() -> None:
        delivered.append(1)
        assert session.post(turn, lambda: delivered.append(2))
        assert session.peer_cancel(turn, "ack")

    assert session.trace.counters["active_workers"] == 2
    assert short.post(receive)
    for _ in range(27):
        assert short.post(lambda: delivered.append(1))
    assert not short.post(lambda: delivered.append(1))
    clock.now += 13
    await settle()
    assert session.trace.counters["server_queue_age_us"] == 13
    assert session.trace.counters["active_workers"] == 1
    assert not session.live(turn)


async def test_churn(children: list[Stuck]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = Event()
    delivered: list[int] = []

    def slow() -> None:
        loop.call_soon_threadsafe(started.set)
        release.wait()  # Synthetic controlled return, forbidden for real short work.

    async with Workers(clock, short_slots=1, blocking=blocking) as pool, session.open():
        port = pool.bind(session, short=(slow,))
        for i in range(100):
            started.clear()
            release.clear()
            turn = session.start(i + 1, waiting, "stop")
            await settle()
            until = clock.now + 500_000
            try:
                short = port.try_acquire(turn, until, slow)
                hung = port.try_acquire(turn, until, blocking)
                assert short and hung and pool.usage == (1, 1)
                assert not port.try_acquire(turn, until, slow)
                assert not port.try_acquire(turn, until, blocking)
                clock.now += 11
                await started.wait()
                assert children[i].actions == ["start"]

                dispatch_age = session.trace.counters["server_queue_age_us"]
                await full_ingress(clock, session, turn, short, delivered)
                trace = session.trace
                abort = clock.now
                await clock.advance(10_000)
                assert children[i].actions == ["start", "terminate", "kill", "wait"]
                assert pool.usage == (1, 0)
                assert trace.markers["server_workers_reclaimed"] is None
                assert trace.markers["server_abort_local_work_stopped"] is None
                late = await asyncio.to_thread(short.post, lambda: delivered.append(2))
                assert not late
            finally:
                release.set()
            await short.join()
            await settle()
            assert dispatch_age == 11
            assert await session.settled()
            assert trace.markers["server_workers_reclaimed"] == abort + 10_001
            assert trace.markers["server_abort_local_work_stopped"] == abort + 10_001
            assert trace.counters["queue_high_water"] == 28
            assert trace.counters["active_workers"] == 0
            assert pool.usage == (0, 0) and clock.pending == 0
        assert delivered == [1] * 100
    assert len(children) == 101 and children[-1].actions == ["kill", "wait"]


async def test_late_callback_in_live_turn() -> None:
    clock = Clock()
    session = make(Peer(), clock)
    entered = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    effects: list[int] = []

    def work() -> None:
        loop.call_soon_threadsafe(entered.set)
        release.wait()

    async with Workers(clock, short_slots=1) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        port = pool.bind(session, short=(work,))
        lease = port.try_acquire(turn, 70_000, work)
        assert lease
        try:
            await entered.wait()
            assert lease.post(lambda: effects.append(1))
            lease.cancel(100_000)
            assert not port.try_acquire(turn, 70_000, work)
            assert not await asyncio.to_thread(lease.post, lambda: effects.append(2))
        finally:
            release.set()
        await lease.join()
        assert port.try_acquire(turn, 70_000, work)
        assert not await asyncio.to_thread(lease.post, lambda: effects.append(3))
        assert not effects and session.live(turn)


async def test_short_failure_redacted() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    def fail() -> None:
        raise ValueError("synthetic private detail")

    async with Workers(clock) as pool, session.open():
        f = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session, short=(fail,)).try_acquire(f, 80_000, fail)
        assert lease
        with pytest.raises(WorkerFailed, match="^$"):
            await lease.join()
        await settle()
        assert peer.sent == ["stop"] and not session.trace.counters.get("timeouts")
        assert "synthetic" not in repr(session.trace.snapshot())
        assert not session.live(f) and pool.usage == (0, 0)


async def test_expired_before_entry_and_at_exit(children: list[Stuck]) -> None:
    for at_entry in (True, False):
        clock = Clock()
        session = make(Peer(), clock)
        async with Workers(clock, blocking=blocking) as pool, session.open():
            turn = session.start(1, waiting, "stop")
            port = pool.bind(session)
            assert not port.try_acquire(turn, 77_000, blocking)  # No turn group yet.
            await settle()
            child = children[-1]
            lease = port.try_acquire(turn, 77_000, blocking)
            assert lease
            if not at_entry:
                await settle()
                child.status = 0
                child.exited.set()
            clock.now = 77_000
            await clock.advance(10_000)
            assert not session.live(turn) and pool.usage == (0, 0)
            assert session.trace.counters["timeouts"] == 1
            assert child.actions == ([] if at_entry else ["start", "wait"])


async def test_term_exit_disarms_kill(children: list[Stuck]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 100_000, blocking)
        assert lease
        await settle()
        lease.cancel(100_000)
        children[0].exited.set()
        await clock.advance(100_000)
        assert children[0].actions == ["start", "terminate", "wait"]
        assert pool.usage == (0, 0) and session.live(turn)


async def test_cancel_storm_holds_dispatch_credit(children: list[Stuck]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        port = pool.bind(session)
        lease = port.try_acquire(turn, 70_000, blocking)
        assert lease
        lease.cancel(100_000)
        assert not port.try_acquire(turn, 70_000, blocking)
        await lease.join()
        assert not children[0].actions and not pool.usage[1]


async def test_failed_warm_rolls_back(
    children: list[Stuck], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    with pytest.raises(ValueError):
        Workers(clock, child_slots=0)

    async def broken(effect: Effect) -> Stuck:
        if children:
            raise OSError
        children.append(Stuck())
        return children[0]

    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", broken)
    pool = Workers(clock, blocking=blocking, child_slots=2)
    with pytest.raises(OSError):
        await pool.__aenter__()
    assert children[0].actions == ["kill", "wait"]
    with pytest.raises(RuntimeError):
        await pool.__aenter__()


async def test_shutdown_joins_despite_cancel(children: list[Stuck]) -> None:
    pool = Workers(Clock(), blocking=blocking)
    await pool.__aenter__()
    child = children[0]
    exit_observed = child.exited
    child.exited = asyncio.Event()

    async def wait() -> int:
        await exit_observed.wait()
        child.actions.append("wait")
        return -9

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(child, "wait", wait)
        closing = asyncio.create_task(pool.__aexit__(None, None, None))
        await settle()
        closing.cancel()
        await settle()
        exit_observed.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
    assert child.actions == ["kill", "wait"]


async def test_replacement_failure_closes_lane(
    children: list[Stuck], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    session = make(Peer(), clock)

    async def broken(effect: Effect) -> Stuck:
        raise OSError

    async with Workers(clock, blocking=blocking) as pool, session.open():
        monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", broken)
        port = pool.bind(session)
        turn = session.start(1, waiting, "stop")
        await settle()
        assert port.try_acquire(turn, 500_000, blocking)
        await settle()
        children[0].status = 0
        children[0].exited.set()
        await settle()
        assert not port.try_acquire(turn, 500_000, blocking)
        assert pool.usage == (0, 0)
    assert not pool.bind(session).try_acquire(turn, 500_000, blocking)


async def test_queued_short_never_executes_after_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    loop = asyncio.get_running_loop()
    session = make(Peer(), clock)
    callbacks: list[Effect] = []
    executed: list[bool] = []
    completion: asyncio.Future[None] = loop.create_future()

    def queue(executor: object, callback: Effect) -> asyncio.Future[None]:
        callbacks.append(callback)
        return completion

    def work() -> None:
        executed.append(True)

    monkeypatch.setattr(loop, "run_in_executor", queue)
    async with Workers(clock, short_slots=1) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        port = pool.bind(session, short=(work,))
        lease = port.try_acquire(turn, 700_000, work)
        assert lease
        await settle()
        lease.cancel(100_000)
        assert not port.try_acquire(turn, 700_000, work)
        callbacks.pop()()
        clock.now = 100_001
        assert pool.usage == (1, 0)
        completion.set_result(None)
        await lease.join()
        await settle()
        assert not executed and pool.usage == (0, 0)
        assert not session.trace.counters.get("timeouts")


async def test_executor_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(executor: object, callback: Effect) -> None:
        raise RuntimeError

    def work() -> None:
        pytest.fail("unavailable executor")

    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        monkeypatch.setattr(asyncio.get_running_loop(), "run_in_executor", reject)
        lease = pool.bind(session, short=(work,)).try_acquire(turn, 100_000, work)
        assert lease
        await settle()
        assert not session.live(turn) and pool.usage == (0, 0)


async def test_tighter_cancel_with_pending_kill(children: list[Stuck]) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease
        await settle()
        lease.cancel(100_000)
        lease.cancel(2_000)
        lease.cancel(1_000)
        signalled = children[0].actions.copy()
        await clock.advance(10_000)
        assert children[0].actions == ["start", "terminate", "kill", "wait"]
        assert signalled == ["start", "terminate", "kill"]
        assert not session.trace.counters.get("timeouts")
        assert clock.now == 10_000 and pool.usage == (0, 0)
