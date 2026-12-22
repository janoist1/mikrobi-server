"""One absolute limit per abort, with punctual timers and with every supported delay together."""

import asyncio
from collections.abc import Callable
from threading import Event

import pytest

from mikrobi.runtime_workers.pool import Lease, Workers
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session, WorkerFailed, WorkerTimeout
from tests.harness.clock import Clock, _poll, settle
from tests.sv_006.test_boundaries import LateClock, LoadedClock
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_052.test_review5 import exiting
from tests.sv_052.test_workers import Stuck, blocking

pytestmark = pytest.mark.asyncio


class ChargedClock(LoadedClock):
    """Timers wake 20 ms late, and from then on every pass with ready work costs 10 ms."""

    cost = 10_000
    _now = 0
    _charging = False

    @property
    def now(self) -> int:
        return self._now

    @now.setter
    def now(self, value: int) -> None:
        self._now = max(value, self._now)  # The pump may still hold an older timer.

    def _pass(self) -> None:
        ready = asyncio.get_running_loop()._ready  # type: ignore[attr-defined]
        self._charging = any(handle._callback is not _poll for handle in ready)
        if self._charging:
            self.now += self.cost
            asyncio.get_running_loop().call_soon(self._pass)

    async def delay(self, us: int) -> None:
        await super().delay(us)
        self._charge()

    def _charge(self) -> None:
        if not self._charging:
            self._charging = True
            self.now += self.cost  # This pass, spent before the woken task got its turn.
            asyncio.get_running_loop().call_soon(self._pass)


class TimedPeer(Peer):
    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self.clock = clock
        self.ended: list[int] = []

    def abort(self, code: int) -> None:
        self.ended.append(self.clock.now)
        super().abort(code)


CLOCKS = [Clock, LateClock, ChargedClock]
CAUSES: dict[str, Callable[[Session, Fence], object]] = {
    "local": lambda session, turn: session.cancel(turn, "stop"),
    "peer": lambda session, turn: session.peer_cancel(turn, "ack"),
}


@pytest.mark.parametrize("clock_type", CLOCKS)
@pytest.mark.parametrize("cause", CAUSES)
@pytest.mark.parametrize("stuck", ["worker", "turn", "both"])
async def test_work_that_never_ends(
    delayed: Stuck, clock_type: type[Clock], cause: str, stuck: str
) -> None:
    clock = clock_type()
    peer = TimedPeer(clock)
    session = make(peer, clock)
    release = asyncio.Event()

    async def swallow(turn: Fence) -> str:
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass
        return "end"

    guard = exiting(delayed, release)
    async with Workers(clock, blocking=blocking) as pool, session.open(), guard:
        turn = session.start(1, waiting if stuck == "worker" else swallow, "stop")
        await settle()
        if stuck != "turn":
            assert pool.bind(session).try_acquire(turn, 500_000, blocking)
            await settle()
        assert CAUSES[cause](session, turn)
        await clock.advance(1_000_000)
        assert peer.closed == [1011] and session.trace.counters["timeouts"] == 1
        # Only a worker's exit is worth waiting for. The backoff never steps over the cutoff.
        punctual = 30_000 if stuck == "turn" else 60_000
        expected = {Clock: punctual, LateClock: punctual + 5_000}
        assert peer.ended[0] == expected.get(clock_type, peer.ended[0]) <= 100_000
        assert session.trace.markers["server_abort_local_work_stopped"] is None


async def test_backoff_never_steps_over_the_cutoff(delayed: Stuck) -> None:
    clock = LateClock()
    peer = TimedPeer(clock)
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert session.peer_cancel(turn, "ack")
        await clock.advance(34_999)
        clock.lag = 0  # Only the first wake is 5 ms late, so 10 ms steps would miss 60 ms.
        await clock.advance(100_000)
        assert peer.ended == [60_000]


@pytest.mark.parametrize("cause", CAUSES)
@pytest.mark.parametrize("exit_us", [59_999, 60_000])
async def test_window_is_kept_only_for_work_that_ended(
    delayed: Stuck, cause: str, exit_us: int
) -> None:
    clock = Clock()
    peer = TimedPeer(clock)
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert CAUSES[cause](session, turn)
        await clock.advance(exit_us)
        delayed.exited.set()
        await settle()
        kept = exit_us < 60_000
        assert peer.closed == ([] if kept else [1011])
        assert session.trace.counters.get("timeouts", 0) == int(not kept)
        assert session.trace.markers["server_abort_local_work_stopped"] == exit_us + 1
        if kept and cause == "local":
            await clock.advance(999_999 - exit_us)
            assert session.acknowledge(turn) and not peer.closed


@pytest.mark.parametrize("contained", [False, True])
@pytest.mark.parametrize("local", [False, True])
async def test_overrun_is_counted_on_a_closed_socket(
    delayed: Stuck, contained: bool, local: bool
) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    release = asyncio.Event()

    async def swallow(turn: Fence) -> str:
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass
        return "end"

    guard = exiting(delayed, release)
    async with Workers(clock, blocking=blocking) as pool, session.open(), guard:
        turn = session.start(1, swallow, "stop")
        await settle()
        if contained:
            assert pool.bind(session).try_acquire(turn, 500_000, blocking)
            await settle()
        if local:
            assert session.cancel(turn, "stop")
            await clock.advance(20_000)
        session.close()
        assert not session.trace.counters.get("timeouts")
        await clock.advance(1_000_000)
        assert session.trace.counters["timeouts"] == 1 and peer.closed == [1000]


@pytest.mark.parametrize("clock_type", CLOCKS)
@pytest.mark.parametrize("lane", ["contained", "short"])
@pytest.mark.parametrize("ending", [False, True])
async def test_hang_on_a_retired_stream_fails_the_turn(
    delayed: Stuck, clock_type: type[Clock], lane: str, ending: bool
) -> None:
    clock = clock_type()
    peer = TimedPeer(clock)
    session = make(peer, clock)
    loop = asyncio.get_running_loop()
    started, finish, hung = asyncio.Event(), asyncio.Event(), Event()

    def hang() -> None:
        loop.call_soon_threadsafe(started.set)
        hung.wait()

    async def work(turn: Fence) -> str:
        await finish.wait()
        return "end"

    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        try:
            turn = session.start(1, work, "stop")
            await settle()
            stream = session.stream(turn, 1)
            port = pool.bind(session, short=(hang,))
            job = hang if lane == "short" else blocking
            assert port.try_acquire(stream, 500_000, job)
            if lane == "short":
                await started.wait()
            await settle()
            assert session.retire(stream)
            replacement = session.stream(turn, 2)
            if ending:
                finish.set()
            await clock.advance(69_999)  # Not earlier than one late wake and one pass need.
            assert session.live(replacement) and not peer.sent
            await clock.advance(400_000)
            failed = session.trace.markers["server_abort_received"]
            assert failed and failed - 1 <= 100_000 and peer.sent == ["stop"]
            assert peer.closed == [1011] and peer.ended[0] - failed <= 100_000
        finally:
            hung.set()


async def direct(lease: Lease) -> None:
    await lease.join()


async def gathered(lease: Lease) -> None:
    await asyncio.gather(lease.join(), asyncio.sleep(0))


async def grouped(lease: Lease) -> None:
    async with asyncio.TaskGroup() as group:
        group.create_task(lease.join())


@pytest.mark.parametrize("clock_type", CLOCKS)
@pytest.mark.parametrize("join", [direct, gathered, grouped])
@pytest.mark.parametrize("limits", [(), (100_000,), (100_000, 90_000)])
async def test_turn_code_resumes_inside_the_limit(
    delayed: Stuck,
    clock_type: type[Clock],
    join: Callable[[Lease], object],
    limits: tuple[int, ...],
) -> None:
    clock = clock_type()
    session = make(Peer(), clock)
    ended: list[int] = []
    caught: list[BaseException] = []

    async def work(turn: Fence) -> str:
        lease = pool.bind(session).try_acquire(turn, 500_000 if limits else 100_000, blocking)
        assert lease
        await asyncio.sleep(0)
        for limit in limits:
            lease.cancel(limit)
        try:
            await join(lease)  # type: ignore[misc]
        except BaseException as error:
            ended.append(clock.now)
            caught.append(error)
            raise
        return "end"

    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, work, "stop")
        await clock.advance(200_000)
        limit = limits[-1] if limits else 100_000
        assert len(ended) == 1 and ended[0] <= limit
        if clock_type is ChargedClock and join is not direct:
            assert ended == [limit]  # The margin has nothing to spare on the deepest path.
        error = caught[0]
        if isinstance(error, BaseExceptionGroup):
            (error,) = error.exceptions
        assert isinstance(error, WorkerTimeout) and not session.live(turn)


@pytest.mark.parametrize("deadline_us", [60_000, 60_001])
async def test_budget_that_cannot_run_is_refused(deadline_us: int) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    ran: list[bool] = []

    def work() -> None:
        ran.append(True)

    async with Workers(clock) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session, short=(work,)).try_acquire(turn, deadline_us, work)
        assert bool(lease) is (deadline_us > 60_000)
        if lease:
            await lease.join()
        assert ran == ([True] if lease else []) and session.live(turn)
        assert not session.trace.counters.get("timeouts")


async def test_callbacks_end_at_the_work_deadline() -> None:
    clock = Clock()
    session = make(Peer(), clock)
    entered, release = asyncio.Event(), Event()
    loop = asyncio.get_running_loop()
    effects: list[int] = []

    def work() -> None:
        loop.call_soon_threadsafe(entered.set)
        release.wait()

    async with Workers(clock) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session, short=(work,)).try_acquire(turn, 70_000, work)
        assert lease
        try:
            await entered.wait()
            clock.now = 69_999
            assert lease.post(lambda: effects.append(1))
            await settle()
            assert effects == [1] and lease.post(lambda: effects.append(2))
            clock.now = 70_000
            assert not lease.post(lambda: effects.append(3))
            await settle()
            assert effects == [1] and session.trace.counters["stale_effects"] == 2
        finally:
            release.set()


async def test_fence_escalates_an_earlier_cancel(delayed: Stuck) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease
        await settle()
        lease.cancel(100_000)
        assert delayed.actions == ["start", "terminate"]
        assert session.peer_cancel(turn, "ack")
        assert delayed.actions == ["start", "terminate", "kill"]


async def test_short_limit_shortens_the_grace(delayed: Stuck) -> None:
    clock = Clock()
    session = make(Peer(), clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease
        await settle()
        lease.cancel(62_000)
        await clock.advance(1_999)
        assert delayed.actions == ["start", "terminate"]
        await clock.advance(1)
        assert delayed.actions == ["start", "terminate", "kill"]


@pytest.mark.parametrize("inside", [False, True])
async def test_join_reports_failed_work(inside: bool) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    seen: list[str] = []

    def work() -> None:
        raise ValueError("synthetic private detail")

    async def join(turn: Fence) -> None:
        try:
            await lease.join()
        except WorkerFailed as error:
            seen.append(repr(error) + repr(error.__context__))
            assert not session.live(turn) and not session.send(turn, "answer")

    async with Workers(clock) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        acquired = pool.bind(session, short=(work,)).try_acquire(turn, 500_000, work)
        assert acquired
        lease = acquired
        if inside:
            assert session.spawn(turn, join)
        else:
            outside = asyncio.create_task(join(turn))
        await lease._released.wait()
        await settle()
        if not inside:
            await outside
        assert len(seen) == 1 and "synthetic" not in seen[0]
        assert peer.sent == ["stop"] and not session.trace.counters.get("timeouts")
        with pytest.raises(WorkerFailed):  # Also for whoever asks later.
            await lease.join()


@pytest.mark.parametrize("lost", ["start", "status"])
async def test_crash_is_not_a_timeout(
    delayed: Stuck, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    async def unseen() -> bool:
        return False

    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    delayed.fail_start = lost == "start"
    monkeypatch.setattr(delayed, "entered", unseen)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        lease = pool.bind(session).try_acquire(turn, 500_000, blocking)
        assert lease
        with pytest.raises(WorkerFailed):
            await lease.join()
        assert delayed.actions == ["start", "terminate", "kill"] and pool.usage == (0, 1)
        delayed.exited.set()
        await settle()
        assert peer.sent == ["stop"] and not session.trace.counters.get("timeouts")


async def test_posted_effect_that_started_live_fails_its_turn() -> None:
    """The SV-006 rule for effects. A fault of the job itself stays with the lease's stream."""
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    entered, release = asyncio.Event(), Event()
    loop = asyncio.get_running_loop()

    def work() -> None:
        loop.call_soon_threadsafe(entered.set)
        release.wait()

    async with Workers(clock) as pool, session.open():
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        replaced: list[Fence] = []

        def replace() -> None:
            assert session.retire(stream)
            replaced.append(session.stream(turn, 2))
            raise ValueError

        lease = pool.bind(session, short=(work,)).try_acquire(stream, 500_000, work)
        assert lease
        try:
            await entered.wait()
            assert lease.post(replace)
            await settle()
            assert len(replaced) == 1 and not session.live(replaced[0])
            assert peer.sent == ["stop"]
        finally:
            release.set()


async def test_short_jobs_have_their_own_threads() -> None:
    clock = Clock()
    session = make(Peer(), clock)
    release = Event()
    loop = asyncio.get_running_loop()
    others = [loop.run_in_executor(None, release.wait) for _ in range(64)]
    ran: list[bool] = []

    def work() -> None:
        ran.append(True)

    try:
        async with Workers(clock) as pool, session.open():
            turn = session.start(1, waiting, "stop")
            await settle()
            lease = pool.bind(session, short=(work,)).try_acquire(turn, 500_000, work)
            assert lease
            try:
                async with asyncio.timeout(5):
                    await lease.join()
                assert ran == [True]
            finally:
                release.set()  # The pool drains only after its job had a thread.
    finally:
        release.set()
        await asyncio.gather(*others)
