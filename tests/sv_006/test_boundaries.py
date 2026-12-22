"""Public adapter boundaries with a synthetic socket and virtual time."""

import asyncio
from threading import Thread

import pytest

from mikrobi.sessions.core.ports import Fence, Priority
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import PACKET, Peer, done, make, waiting

pytestmark = pytest.mark.asyncio


class LateClock(Clock):
    async def delay(self, us: int) -> None:
        await super().delay(us + 5_000)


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
        assert peer.closed == [1011]
        marks = session.trace.markers
        start = marks["server_abort_received"]
        stop = marks["server_abort_local_work_stopped"]
        assert start == 43 and stop is not None
        assert aborted[0] - 42 <= 100_000 and stop - start <= 100_000
        assert peer.sent == ([] if blocked else ["ack"])


@pytest.mark.parametrize("replaced", [True, False])
async def test_settled_waits_only_for_local_join(replaced: bool) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    async def work(f: Fence) -> str:
        try:
            return await waiting(f)
        finally:
            await clock.delay(60_000)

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
        await clock.advance(59_999)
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
        local.append(session.local_deadline_us)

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
