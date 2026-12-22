"""Public adapter boundaries with a synthetic socket and virtual time."""

import asyncio
from collections.abc import Callable
from threading import Thread

import pytest

from mikrobi.sessions.core.ports import Fence, Frame, Priority
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import PACKET, Peer, done, make, waiting

pytestmark = pytest.mark.asyncio


class EarlyClock(Clock):
    async def delay(self, us: int) -> None:
        await super().delay(us - 1 if us > 1 else us)


class LateClock(Clock):
    lag = 5_000
    onset = 0
    woken: Callable[[], None] | None = None  # Runs in the pass of the woken task.

    async def delay(self, us: int) -> None:
        await super().delay(us + self.lag if self.now >= self.onset else us)
        if self.woken:
            self.woken()


class BusyClock(LateClock):
    lag = 15_000


class LoadedClock(LateClock):
    lag = 20_000


class BurstClock(LoadedClock):
    onset = 30_000


@pytest.mark.parametrize("blocked", [True, False])
async def test_abort_with_late_wakes(blocked: bool) -> None:
    clock = LateClock()
    aborted: list[int] = []

    class TimedPeer(Peer):
        def abort(self, code: int) -> None:
            aborted.append(clock.now)
            super().abort(code)

    peer = TimedPeer()
    session = make(peer, clock)
    if blocked:
        peer.ready.clear()

    async def work(f: Fence) -> str:
        try:
            return await waiting(f)
        finally:
            if not blocked:
                try:
                    try:
                        await clock.delay(200_000)
                    finally:
                        await clock.delay(200_000)
                finally:
                    await clock.delay(200_000)

    async with session.open():
        f = session.start(1, work, "stop")
        await clock.advance(42)
        assert session.peer_cancel(f, "ack")
        await clock.advance(500_000)
        # Cleanup that ends when it is interrupted, 5 ms late, keeps the socket.
        assert peer.closed == ([1011] if blocked else [])
        marks = session.trace.markers
        start = marks["server_abort_received"]
        stop = marks["server_abort_local_work_stopped"]
        assert start == 43 and stop is not None and stop - start <= 100_000
        assert blocked or stop - start == 25_000
        assert aborted == ([65_042] if blocked else [])
        assert peer.sent == ([] if blocked else ["ack"])


@pytest.mark.parametrize("replaced", [True, False])
async def test_settled_waits_only_for_local_join(replaced: bool) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    async def work(f: Fence) -> str:
        try:
            return await waiting(f)
        finally:
            await clock.delay(20_000)

    async with session.open():
        assert await session.settled()
        f = session.start(1, work, "stop")
        await settle()
        assert session.peer_cancel(f, "ack")
        await settle()
        assert peer.sent == ["ack"]
        with pytest.raises(RuntimeError):
            session.start(2, done, "stop")
        pending = asyncio.create_task(session.settled())
        await clock.advance(19_999)
        premature = pending.done()
        peer.current = not replaced
        await clock.advance(1)
        assert not premature
        if replaced:
            assert pending.done() and not pending.result() and peer.closed == [1008]
            return
        assert pending.done() and pending.result()
        second = session.start(2, waiting, "stop")
        assert not await session.settled()
        assert session.cancel(second, "stop")
        await settle()
        assert not await session.settled()
        assert session.acknowledge(second) and await session.settled()


async def test_full_socket_queue_preserves_crossed_controls() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "stop")
        for _ in range(28):
            assert session.send(session.socket_fence, "job")
        for _ in range(2):
            assert session.send(session.socket_fence, "health", Priority.HEALTH)
        assert session.cancel(f, "cancel")
        assert session.peer_cancel(f, "ack")
        assert session.output_depth == 32
        await settle()
        assert peer.sent == ["health", "health", "cancel", "ack"] + ["job"] * 28
        assert session.acknowledge(f) and await session.settled()


async def test_socket_controls_use_one_writer() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    other = make(Peer(), clock)
    async with session.open(), other.open():
        sock = session.socket_fence
        assert not other.send(sock, "foreign")
        assert not session.send(sock, PACKET)
        assert not session.send(sock, "stop", Priority.CANCEL)
        assert not session.send(sock, "end", Priority.CLOSE)
        assert not session.send(sock, "filler", Priority.FILLER)
        assert not session.send(Fence(sock.epoch, 0), "copy")
        assert session.send(sock, "job")
        first = session.start(1, done, "stop")
        await settle()
        assert not session.send(first, "old")
        assert session.send(sock, "call")
        assert session.send(sock, "health", Priority.HEALTH)
        await settle()
        assert peer.sent == ["job", "end", "health", "call"]
        assert await session.send_control(sock, "goodbye")
    assert peer.sent[-1] == "goodbye" and not session.send(sock, "late")


async def test_cancel_keeps_unrelated_socket_controls() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.send(session.socket_fence, "job")
        assert session.send(f, "old")
        assert session.peer_cancel(f, "ack")
        await settle()
        assert peer.sent == ["ack", "job"]


async def test_error_commit_before_cancel() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.drained.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        committed = asyncio.create_task(session.send_control(f, "retry_capture"))
        await settle()
        assert committed.done() and committed.result() and peer.busy
        assert session.cancel(f, "backpressure")
        peer.drained.set()
        await settle()
        assert peer.sent == ["retry_capture", "backpressure"]
        assert not await session.send_control(f, "late")


@pytest.mark.parametrize("close", [False, True])
async def test_withdrawn_control_unblocks_sender(close: bool) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        committed = asyncio.create_task(session.send_control(f, "retry_capture"))
        await settle()
        assert not committed.done()
        if close:
            session.close()
        else:
            assert session.peer_cancel(f, "ack")
        await settle()
        assert committed.done() and not committed.result() and not peer.sent


async def test_reply_drain_excludes_playback() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "stop")
        stream = session.stream(f, 2)
        assert session.send(stream, PACKET)
        await clock.advance(10)
        peer.drained.clear()
        assert session.send(stream, PACKET)
        await clock.advance(20)
        early = session.retire(stream)
        peer.drained.set()
        await clock.advance(3_000_000)
        assert not early and session.retire(stream)
        assert session.peer_cancel(f, "ack")
        marks = session.trace.markers
        assert marks["server_socket_write"] == 1
        assert marks["server_output_drained"] == 31


async def test_health_cannot_consume_terminal_slots() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, done, "stop")
        for _ in range(28):
            assert session.post(f, lambda: None)
            assert session.send(f, "data")
        for _ in range(4):
            session.post(f, lambda: None, Priority.HEALTH)
            session.send(f, "health", Priority.HEALTH)
        assert session.post(f, lambda: None, Priority.CANCEL)
        assert session.post(f, lambda: None, Priority.CLOSE)
        assert session.mailbox_depth == 32
        peer.ready.clear()
        await settle()
        assert not peer.closed and session.output_depth == 31
        peer.ready.set()
        await settle()
        assert peer.sent == ["health"] * 2 + ["data"] * 28 + ["end"]


async def test_stale_refusals_stay_with_attempt() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        first = session.start(1, waiting, "stop")
        stream = session.stream(first, 2)
        old = session.trace
        assert session.peer_cancel(first, "ack")
        await settle()
        assert not session.send(stream, PACKET)
        assert not session.mark(first, "server_first_opus")
        assert not session.post(first, lambda: pytest.fail("late"))
        assert old.counters["stale_outputs"] == 1 and old.counters["stale_effects"] == 2
        session.start(2, waiting, "stop")
        worker = Thread(target=lambda: session.post(stream, lambda: pytest.fail("late")))
        worker.start()
        worker.join()
        assert old.counters["stale_effects"] == 3
        assert not session.send(first, "late")
        assert old.counters["stale_outputs"] == 2
        counts = session.trace.snapshot()["counters"]
        assert isinstance(counts, dict)
        assert counts["stale_outputs"] is None and counts["stale_effects"] is None


async def test_cancel_hook_release_and_reuse() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    observed: list[int] = []
    async with session.open():
        f = session.start(1, waiting, "stop")
        old = session.on_cancel(f, "model", lambda _: pytest.fail("released"))
        assert old and old.release()
        assert not old.post_cancel(f, "completed")
        new = session.on_cancel(f, "model", observed.append)
        assert new and not old.release()
        assert not session.on_cancel(f, "model", observed.append)
        assert session.peer_cancel(f, "ack")
        assert not new.release() and observed == [1_000_000]
        assert not old.post_cancel(f, "completed")


async def test_worker_deadline_and_retired_completion() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    local: list[int] = []
    remote: list[int] = []

    def dispatch(deadline: int) -> None:
        remote.append(deadline)
        limit = session.local_deadline_us
        assert limit is not None
        local.append(limit)

    async with session.open():
        f = session.start(1, waiting, "stop")
        trace = session.trace
        hook = session.on_cancel(f, "asr", dispatch)
        assert hook
        await clock.advance(42)
        assert session.peer_cancel(f, "ack")
        await settle()
        assert remote == [1_000_042] and local == [100_042]
        second = session.start(2, waiting, "stop")
        await clock.advance(120_000)
        assert not hook.post_cancel(second, "completed")
        assert not hook.post_cancel(Fence(f.epoch, 1), "completed")
        results: list[bool] = []

        def report() -> None:
            for step in ("acknowledged", "completed", "completed", "dispatched"):
                results.append(hook.post_cancel(f, step))

        worker = Thread(target=report)
        worker.start()
        worker.join()
        assert results == [True, True, False, False]
        assert trace.markers["server_asr_cancel_completed"] == 120_043
        assert "server_asr_cancel_completed" not in session.trace.markers
        assert session.live(second) and peer.sent == ["ack"]


@pytest.mark.parametrize(
    ("clock_type", "depth", "load_us", "wake", "closed"),
    [
        (LateClock, 5, 0, 25_000, []),  # Ended before 30 ms.
        (LateClock, 32, 0, 25_000, []),
        (LateClock, 5, 3_000, 25_000, [31_000]),
        (LateClock, 5, 5_000, 25_000, [30_000]),
        (LoadedClock, 2, 10_000, 40_000, [50_000]),
        (BurstClock, 2, 10_000, 20_000, [30_000]),
        (LoadedClock, 3, 10_000, 40_000, [50_000]),
    ],
)
async def test_deep_cleanup_includes_loaded_join(
    clock_type: type[LateClock], depth: int, load_us: int, wake: int, closed: list[int]
) -> None:
    """Charge each ready-queue pass, including the timer's, the group and owner callbacks."""
    clock = clock_type()
    passes = 1 + depth + 3
    refused: list[bool] = []
    loop = asyncio.get_running_loop()
    entries: list[int] = []
    aborted: list[int] = []

    def load(left: int) -> None:
        clock.now += load_us
        if left > 1:
            loop.call_soon(load, left - 1)

    clock.woken = lambda: load(passes)

    class LoadedPeer(Peer):
        def abort(self, code: int) -> None:
            aborted.append(clock.now)
            super().abort(code)

    async def nested(f: Fence, level: int) -> str:
        if not level:
            return await waiting(f)
        try:
            return await nested(f, level - 1)
        finally:
            refused.append(not session.send(f, "late"))
            refused.append(not session.post(f, lambda: entries.append(-1)))
            refused.append(not session.mark(f, "server_endpoint_decided"))
            entries.append(level)
            await clock.delay(200_000)

    peer = LoadedPeer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, lambda token: nested(token, depth), "stop")
        await settle()
        assert session.peer_cancel(f, "ack")
        await clock.advance(500_000)
        assert entries == list(range(1, depth + 1))
        assert aborted == closed and peer.closed == [1011] * len(closed)
        assert session.trace.counters.get("timeouts", 0) == len(closed)
        assert refused == [True] * (depth * 3) and peer.sent == ["ack"]
        marks = session.trace.markers
        start, stop = marks["server_abort_received"], marks["server_abort_local_work_stopped"]
        assert start is not None and stop is not None
        assert stop - start == wake + passes * load_us
        if depth == 3:  # Outside the two-level contract. Never clamp the measurement.
            assert stop - start > 100_000
        else:
            assert stop - start <= 100_000
        assert clock.pending == 0


async def test_local_deadline_belongs_to_one_turn() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    assert session.local_deadline_us is None
    async with session.open():
        first = session.start(1, waiting, "stop")
        await clock.advance(17)
        assert session.peer_cancel(first, "ack")
        await settle()
        assert session.local_deadline_us == 100_017
        session.start(2, waiting, "stop")
        assert session.local_deadline_us is None


@pytest.mark.parametrize("reason", ["replacement", "cancel", "retire"])
async def test_queued_stale_effect_counted_once(reason: str) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    delivered: list[int] = []
    async with session.open():
        f = session.start(1, waiting, "stop")
        await settle()
        stream = session.stream(f, 2)
        assert session.post(stream, lambda: delivered.append(1), Priority.HEALTH)
        assert session.post(f, lambda: delivered.append(2))
        if reason == "replacement":
            peer.current = False
        elif reason == "cancel":
            assert session.peer_cancel(f, "ack")
        else:
            assert session.retire(stream)
        await settle()
        assert delivered == ([2] if reason == "retire" else [])
        assert session.trace.counters.get("stale_effects") == (1 if reason == "retire" else 2)
        assert session.mailbox_depth == 0


@pytest.mark.parametrize("drain", [False, True])
@pytest.mark.parametrize("elapsed", [235_000, 249_999, 250_000])
async def test_ordinary_write_window(drain: bool, elapsed: int) -> None:
    """Commit and drain share the full window, even if expiry wakes late."""
    clock = LateClock() if elapsed == 250_000 else Clock()
    peer = Peer()
    session = make(peer, clock)
    blocked = peer.drained if drain else peer.ready
    blocked.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.send(session.stream(f, 2), PACKET)
        await clock.advance(elapsed)
        assert peer.busy and not peer.closed
        blocked.set()
        await clock.advance(30_000)
        timely = elapsed < 250_000
        assert peer.sent == ([PACKET] if timely or drain else [])
        assert peer.closed == ([] if timely else [1011])
        assert session.trace.markers["server_socket_write"] == (elapsed + 1 if timely else None)
        assert session.trace.counters.get("timeouts", 0) == int(not timely)


@pytest.mark.parametrize("clock_type", [EarlyClock, LateClock, LoadedClock])
@pytest.mark.parametrize("drain", [False, True])
async def test_write_timer_covers_commit_and_drain(clock_type: type[Clock], drain: bool) -> None:
    clock, peer = clock_type(), Peer()
    session = make(peer, clock)
    (peer.drained if drain else peer.ready).clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.send(f, "data")
        lag = clock.lag if isinstance(clock, LateClock) else 0
        await clock.advance(249_999 + lag)
        assert peer.busy and not peer.closed
        await clock.advance(1)
        assert peer.closed == [1011]
        assert peer.sent == (["data"] if drain else [])
        assert session.trace.counters["timeouts"] == 1


@pytest.mark.parametrize("clock_type", [Clock, EarlyClock, LateClock, BusyClock, LoadedClock])
@pytest.mark.parametrize("answer", [999_999, 1_000_000, None])
async def test_ack_window_survives_timer_skew(clock_type: type[Clock], answer: int | None) -> None:
    clock, peer = clock_type(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.cancel(f, "cancel")
        await clock.advance(30_000)
        peer.ready.set()
        lag = clock.lag if isinstance(clock, LateClock) else 0
        timely = answer == 999_999
        if answer is None:
            await clock.advance(999_999 + lag)
            assert not peer.closed
            await clock.advance(1)
        else:
            await clock.advance(answer)
            assert session.acknowledge(f) == timely
            await clock.advance(1 + lag)
        assert peer.sent == ["cancel"]
        assert peer.closed == ([] if timely else [1011])
        assert session.trace.counters.get("timeouts", 0) == int(not timely)


async def test_control_timer_rearms_after_early_wake() -> None:
    clock, peer = EarlyClock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.peer_cancel(f, "ack")
        await clock.advance(59_999)
        assert peer.busy and not peer.closed
        await clock.advance(1)
        assert peer.closed == [1011] and session.trace.counters["timeouts"] == 1


@pytest.mark.parametrize("replace", [False, True])
async def test_committed_receipt_survives_close(replace: bool) -> None:
    class ClosingPeer(Peer):
        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            await super().send(frame, allowed, committed)
            if replace:
                self.current = False
            else:
                session.close()

    clock, peer = Clock(), ClosingPeer()
    session = make(peer, clock)
    async with session.open():
        token = session.start(1, waiting, "stop") if replace else session.socket_fence
        frame = "retry_capture" if replace else "goodbye"
        assert await session.send_control(token, frame)
        assert peer.sent == [frame] and peer.closed == [1008 if replace else 1000]
        assert not session.send(token, "late")


@pytest.mark.parametrize("elapsed", [249_999, 250_000])
async def test_write_commit_checks_hard_limit(elapsed: int) -> None:
    class DelayedCommit(Peer):
        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            # The loop stalls inside the adapter before the watchdog gets a turn.
            clock.now += elapsed
            await super().send(frame, allowed, committed)

    clock, peer = Clock(), DelayedCommit()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.send(f, "data")
        await settle()
        assert peer.sent == (["data"] if elapsed < 250_000 else [])
        assert peer.closed == ([] if elapsed < 250_000 else [1011])


@pytest.mark.parametrize("clock_type", [LoadedClock, BurstClock])
@pytest.mark.parametrize("control", [False, True])
async def test_blocked_socket_at_lag_limit(clock_type: type[Clock], control: bool) -> None:
    clock = clock_type()
    loop = asyncio.get_running_loop()
    aborted: list[int] = []

    def charge_pass() -> None:
        clock.now += 10_000

    class LoadedPeer(Peer):
        def abort(self, code: int) -> None:
            aborted.append(clock.now)
            loop.call_soon(charge_pass)
            super().abort(code)

    peer = LoadedPeer()
    peer.ready.clear()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "stop")
        await clock.advance(30_000)
        start = clock.now
        # Charge a pass between receipt or write start and arming the timer.
        if control:
            loop.call_soon(charge_pass)
            assert session.peer_cancel(f, "ack")
        else:
            assert session.send(f, "data")
            loop.call_soon(charge_pass)
        await clock.advance(500_000)
        assert aborted == [start + (80_000 if control else 270_000)]
        assert peer.closed == [1011] and not peer.sent
        assert session.trace.counters["timeouts"] == 1
