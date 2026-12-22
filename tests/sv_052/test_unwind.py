"""Reviews 9 to 13: a worker that did exit costs neither the successor nor the peer's window."""

import asyncio
from collections.abc import Callable
from itertools import product

import pytest

from mikrobi.runtime_workers.pool import Lease, Workers
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_052.test_limits import CLOCKS, ChargedClock, TimedPeer, direct, gathered, grouped
from tests.sv_052.test_review5 import exiting
from tests.sv_052.test_workers import Stuck, blocking

pytestmark = pytest.mark.asyncio


class ExitClock(ChargedClock):
    """The worker exits as soon as time reaches `exit_us`, between any two timers."""

    exit_us = 0
    exited: asyncio.Event | None = None

    @property
    def now(self) -> int:
        return self._now

    @now.setter
    def now(self, value: int) -> None:
        self._now = max(value, self._now)
        if self.exited and self._now >= self.exit_us:
            self.exited.set()


@pytest.mark.parametrize("lag", [0, 20_000])
@pytest.mark.parametrize("exit_us", [40_000, 50_000])
async def test_observed_exit_keeps_the_peers_window(delayed: Stuck, lag: int, exit_us: int) -> None:
    clock, peer = ExitClock(), Peer()
    clock.lag = lag
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        clock.exit_us, clock.exited = exit_us, delayed.exited
        assert session.cancel(turn, "stop")
        await clock.advance(400_000)
        stopped = session.trace.markers["server_abort_local_work_stopped"]
        # The join is still running at the 60 ms cutoff, and ends inside the limit.
        assert stopped is not None and 60_000 < stopped - 1 <= 100_000
        assert not peer.closed and not session.trace.counters.get("timeouts")
        await clock.advance(700_000 - clock.now)
        assert session.acknowledge(turn) and not peer.closed


@pytest.mark.parametrize("clock_type", [Clock, ExitClock])
@pytest.mark.parametrize("exit_us", [10_000, 50_000])
async def test_turn_code_that_never_ends_after_the_exit(
    delayed: Stuck, clock_type: type[Clock], exit_us: int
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
        turn = session.start(1, swallow, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert session.cancel(turn, "stop")
        if isinstance(clock, ExitClock):
            clock.exit_us, clock.exited = exit_us, delayed.exited
        else:
            await clock.advance(exit_us)
            delayed.exited.set()
        await clock.advance(400_000)
        assert pool.usage == (0, 0)
        assert peer.closed == [1011] and session.trace.counters["timeouts"] == 1
        # Counted passes cost no time here, so the end stays at the cutoff.
        assert peer.ended[0] == 60_000 if clock_type is Clock else 60_000 < peer.ended[0] <= 100_000


async def test_exit_in_the_step_of_the_cutoff_gets_all_passes(delayed: Stuck) -> None:
    clock, peer = ExitClock(), Peer()
    clock.lag, clock._charging = 0, True  # Punctual, and no pass costs time.
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        clock.exit_us, clock.exited = 60_000, delayed.exited
        assert session.cancel(turn, "stop")
        await clock.advance(200_000)
        assert session.trace.markers["server_abort_local_work_stopped"] == 60_001
        assert not peer.closed and not session.trace.counters.get("timeouts")


@pytest.mark.parametrize("exited", [False, True])
async def test_late_or_missing_exit_gets_no_extra_passes(delayed: Stuck, exited: bool) -> None:
    clock = ExitClock()
    peer = TimedPeer(clock)
    clock.lag, clock._charging = 0, exited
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
        turn = session.start(1, swallow if exited else waiting, "stop")
        await settle()
        assert pool.bind(session).try_acquire(turn, 500_000, blocking)
        await settle()
        assert session.cancel(turn, "stop")
        if exited:
            delayed.exited.set()
            await clock.advance(49_999)
            clock.lag = 20_000  # The wake for the cutoff is late and its passes cost 10 ms.
            await clock.advance(1)
            clock._charging = False
        await clock.advance(200_000)
        # A worker that still runs ends the socket at once. Else the limit cuts the passes.
        assert peer.ended == [100_000 if exited else 60_000]


@pytest.mark.parametrize("deadline_us, retired_us", [(500_000, 438_000), (100_000, 39_000)])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_retired_work_deadline_spares_the_successor(
    delayed: Stuck, deadline_us: int, retired_us: int, cancelled: bool
) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(turn, 1)
        lease = pool.bind(session).try_acquire(stream, deadline_us, blocking)
        assert lease and session.spawn(stream, lambda _: lease.join())
        await clock.advance(retired_us)
        if cancelled:  # By the stream's owner, just before the retirement.
            lease.cancel(clock.now + 100_000)
        assert session.retire(stream)
        successor = session.stream(turn, 2)
        # Past the work deadline's alarm. The owner's own limit acts at 40 ms.
        await clock.advance(39_999 if cancelled else 69_999)
        assert session.live(successor)
        delayed.exited.set()
        await settle()
        await clock.advance(1_000_000)
        assert session.live(successor) and not peer.sent and not peer.closed
        assert pool.usage == (0, 0) and not session.trace.counters.get("timeouts")


@pytest.mark.parametrize("clock_type", CLOCKS)
@pytest.mark.parametrize("join", [direct, gathered, grouped])
@pytest.mark.parametrize(
    ("before", "after"), [(100_000, None), (None, 100_000), (None, 110_000), (100_000, 90_000)]
)
async def test_retirement_keeps_the_limit_of_a_cancel(
    delayed: Stuck,
    clock_type: type[Clock],
    join: Callable[[Lease], object],
    before: int | None,
    after: int | None,
) -> None:
    clock = clock_type()
    session = make(Peer(), clock)
    streams: list[Fence] = []
    leases: list[Lease] = []
    ended: list[int] = []

    async def work(turn: Fence) -> str:
        streams.append(session.stream(turn, 1))
        lease = pool.bind(session).try_acquire(streams[0], 900_000, blocking)
        assert lease
        leases.append(lease)
        await asyncio.sleep(0)
        if before:
            lease.cancel(before)
        try:
            await join(lease)  # type: ignore[misc]
        finally:
            ended.append(clock.now)
        return "end"

    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        turn = session.start(1, work, "stop")
        await settle()
        await clock.advance(10_000)
        assert session.retire(streams[0]) and session.stream(turn, 2) and not ended
        if after:
            leases[0].cancel(after)
        await clock.advance(200_000)
        limit = after or before
        assert limit and len(ended) == 1 and limit - 60_000 <= ended[0] <= limit


BESIDE = ["nothing", "retire", "cancel", "retire, cancel"]


class HookClock(ChargedClock):
    """Queue `hook` ahead of the tasks that the timers of `at_us` wake."""

    at_us = 0
    hook: Callable[[], None] | None = None

    @property
    def now(self) -> int:
        return self._now

    @now.setter
    def now(self, value: int) -> None:
        self._now = max(value, self._now)
        if self.hook and self._now >= self.at_us:
            asyncio.get_running_loop().call_soon(self._call, self.hook)
            self.hook = None

    def _call(self, hook: Callable[[], None]) -> None:
        self._charge()  # The hook takes its share of the pass that the woken timer started.
        hook()


@pytest.mark.parametrize(("join", "passes"), [(direct, 2), (gathered, 4), (grouped, 4)])
@pytest.mark.parametrize("late_us", [0, 10_000])
@pytest.mark.parametrize(
    ("first_us", "deadline_us", "wake_us", "beside"),
    [
        *product([100_000], [900_000], [60_000], BESIDE),
        *product([100_000], [99_000], [59_000], BESIDE),
        # A retirement alone lifts the bare work deadline. The cancel after it sets a limit again.
        *product([None], [900_000], [860_000], ["nothing", "cancel", "retire, cancel"]),
    ],
)
async def test_a_call_beside_the_waking_alarm_costs_no_pass(
    delayed: Stuck,
    join: Callable[[Lease], object],
    passes: int,
    late_us: int,
    first_us: int | None,
    deadline_us: int,
    wake_us: int,
    beside: str,
) -> None:
    """The alarm wakes 20 ms late, 40 ms before its limit. A call just before it changes nothing.

    The cancel beside it comes 39 ms before its limit. A limit is promised from 60 ms on, so
    here only the earlier limit has to hold.
    """
    clock = HookClock()
    session = make(Peer(), clock)
    ended: list[int] = []

    async def work(turn: Fence) -> str:
        stream = session.stream(turn, 1)
        lease = pool.bind(session).try_acquire(stream, deadline_us, blocking)
        assert lease
        await asyncio.sleep(0)
        if first_us:
            lease.cancel(first_us)

        def call() -> None:
            if "retire" in beside:
                assert session.retire(stream) and session.stream(turn, 2)
            if "cancel" in beside:
                lease.cancel(wake_us + 39_000)

        clock.at_us, clock.hook = wake_us + late_us, call
        try:
            await join(lease)  # type: ignore[misc]
        finally:
            ended.append(clock.now)
        return "end"

    async with Workers(clock, blocking=blocking) as pool, session.open(), exiting(delayed):
        session.start(1, work, "stop")
        await clock.advance(1_000_000)
        assert clock.hook is None and ended == [wake_us + passes * 10_000]
