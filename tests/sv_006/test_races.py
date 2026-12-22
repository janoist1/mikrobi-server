"""Races at ownership boundaries, including equality with deadlines."""

import asyncio
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.sessions.core.ports import Child, Fence, Frame, Priority
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import PACKET, Peer, done, make, waiting

pytestmark = pytest.mark.asyncio


async def test_interrupt_cleanup_at_local_deadline() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    finished: list[int] = []

    async def child(f: Fence) -> None:
        try:
            await waiting(f)
        finally:
            try:
                await clock.delay(200_000)
            finally:
                finished.append(clock.now)

    async def run(f: Fence) -> str:
        assert session.spawn(f, child)
        return "end"

    async with session.open():
        f = session.start(1, run, "stop")
        await clock.advance(42)
        assert session.peer_cancel(f, "ack")
        await clock.advance(19_999)
        assert peer.sent == ["ack"] and not finished
        await clock.advance(1)
        stopped = session.trace.markers["server_abort_local_work_stopped"]
        await clock.advance(100_000)
        assert finished == [20_042] and stopped == 20_043


async def test_callback_rechecks_after_handoff() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    delivered: list[int] = []
    async with session.open():
        f = session.start(1, waiting, "stop")
        await settle()
        assert session.post(f, lambda: delivered.append(1))
        peer.current = False
        await settle()
        assert peer.closed == [1008] and not delivered


async def test_child_rechecks_before_start() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    delivered: list[int] = []

    async def child(f: Fence) -> None:
        delivered.append(1)

    async def run(f: Fence) -> str:
        stream = session.stream(f, 2)
        assert session.spawn(stream, child)
        assert session.retire(stream)
        return "end"

    async with session.open():
        session.start(1, run, "stop", applicable=())
        await settle()
        assert not delivered and peer.sent == ["end"]


async def test_suppressed_cancellation_cannot_finish() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    async def run(f: Fence) -> str:
        try:
            return await waiting(f)
        except asyncio.CancelledError:
            return "obsolete"

    async with session.open():
        f = session.start(1, run, "stop")
        await settle()
        session.peer_cancel(f, "ack")
        await settle()
        assert peer.sent == ["ack"]


async def test_queued_end_can_be_withdrawn() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, done, "stop")
        await settle()
        assert peer.busy and not peer.sent
        assert session.peer_cancel(f, "ack")
        await settle()
        assert session.trace.markers["server_abort_local_work_stopped"] == 1
        assert peer.closed == [1011] and not peer.sent


@pytest.mark.parametrize("terminal", ["ack", "end"])
async def test_oversize_terminal_closes(terminal: str) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    async def oversized(f: Fence) -> str:
        return "x" * 8193

    async with session.open():
        f = session.start(1, oversized, "stop")
        if terminal == "ack":
            assert session.peer_cancel(f, "x" * 8193)
        await settle()
        assert not peer.sent and peer.closed == [1011]


@given(st.lists(st.integers(0, 5), max_size=80, min_size=1))
async def test_interleavings(actions: list[int]) -> None:
    """Compare the uncommitted prefix to an independent ordered model."""
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    expected: list[str] = []
    pending: list[str] = []
    urgent: list[str] = []
    cancelled = False
    answered = False
    async with session.open():
        f = session.start(1, waiting, "cancel")
        for index, action in enumerate(actions):
            match action:
                case 0 | 1:
                    ok = not (answered or cancelled) and len(urgent) + len(pending) < 32
                    ok = ok and (len(urgent) < 2 if action else len(pending) < 28)
                    priority = Priority.HEALTH if action else Priority.NORMAL
                    assert session.send(f, str(index), priority) == ok
                    if ok:
                        (urgent if action else pending).append(str(index))
                case 2:
                    assert session.cancel(f, "cancel") == (not cancelled and not answered)
                    if not cancelled and not answered:
                        pending, urgent, cancelled = [], ["cancel"], True
                case 3:
                    assert session.peer_cancel(f, "ack") != answered
                    if not answered:
                        if not cancelled:
                            pending, urgent = [], []
                        urgent.append("ack")
                        answered = True
                case 4:
                    await settle()
                    expected += urgent + pending
                    assert peer.sent == expected
                    pending, urgent = [], []
                case 5:
                    with pytest.raises(RuntimeError):
                        session.start(1, done, "cancel")
            assert session.output_depth == len(urgent) + len(pending)
        await settle()
        assert peer.sent == expected + urgent + pending


async def test_owner_exit_preserves_cancellation() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    async def owner() -> None:
        async with session.open():
            session.start(1, waiting, "stop")
            await session.receive()

    task = asyncio.create_task(owner())
    await settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert peer.closed == [1000] and not clock.pending
    assert session.trace.markers["server_abort_local_work_stopped"] == 1


async def test_loss_propagates_after_join() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    with pytest.raises(EOFError):
        async with session.open():
            session.start(1, waiting, "stop")
            peer.incoming.put_nowait(None)
            await session.receive()
    assert session.trace.markers["server_abort_local_work_stopped"] == 1
    assert clock.pending == 0


async def test_stale_callback_after_reuse() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        first = session.start(1, waiting, "stop")
        await settle()
        assert session.peer_cancel(first, "ack")
        await settle()
        second = session.start(2, waiting, "stop")
        assert not session.post(first, lambda: pytest.fail("late"))
        assert not session.send(first, "late")
        assert not session.cancel(first, "late")
        assert session.send(second, "current")
        await settle()
        assert peer.sent == ["ack", "current"]


@pytest.mark.parametrize("terminal", ["stop", "end", "ack"])
async def test_commit_precedes_drain(terminal: str) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.drained.clear()
    async with session.open():
        first = session.start(1, done if terminal == "end" else waiting, "stop")
        if terminal == "stop":
            assert session.cancel(first, "stop")
        elif terminal == "ack":
            assert session.peer_cancel(first, "ack")
        await settle()
        assert peer.sent == [terminal] and peer.busy
        old = session.trace
        if terminal == "stop":
            assert session.acknowledge(first)
        if terminal == "end":
            assert old.markers["server_output_drained"] is None
        second = session.start(2, waiting, "stop")
        assert session.send(second, "next")
        await clock.advance(120_000)
        assert not peer.closed and peer.sent == [terminal]
        peer.drained.set()
        await clock.advance(1_000_000)
        assert not peer.closed and peer.sent == [terminal, "next"]
        assert session.live(second)
        if terminal == "end":
            assert old.markers["server_output_drained"] is None
            assert session.trace.markers["server_output_drained"] is None


def nested_cleanup(clock: Clock, stopped: list[int]) -> Child:
    async def child(f: Fence) -> None:
        try:
            try:
                await waiting(f)
            finally:
                await clock.delay(200_000)
        finally:
            try:
                await clock.delay(200_000)
            finally:
                stopped.append(clock.now)

    return child


async def test_nested_cleanup_at_local_deadline() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    stopped: list[int] = []

    async def run(f: Fence) -> str:
        assert session.spawn(f, nested_cleanup(clock, stopped))
        return "end"

    async with session.open():
        f = session.start(1, run, "stop")
        await settle()
        assert session.peer_cancel(f, "ack")
        await clock.advance(19_999)
        assert peer.sent == ["ack"] and not stopped
        await clock.advance(1)
        mark = session.trace.markers["server_abort_local_work_stopped"]
        await clock.advance(200_000)
        assert stopped == [20_000] and mark == 20_001
        assert not peer.closed and not session.trace.counters.get("timeouts")
        assert clock.pending == 0


async def test_commit_starts_ack_timeout() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.drained.clear()
    async with session.open():
        first = session.start(1, waiting, "stop")
        assert session.cancel(first, "stop")
        await clock.advance(40_000)
        peer.drained.set()
        await clock.advance(959_999)
        assert not peer.closed and peer.sent == ["stop"]
        await clock.advance(1)
        assert peer.closed == [1011]


async def test_crossed_cancel_deadline_during_drain() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.drained.clear()
    async with session.open():
        f = session.start(1, done, "stop")
        await settle()
        assert peer.sent == ["end"]
        assert session.peer_cancel(f, "ack")
        await clock.advance(59_999)
        assert not peer.closed
        await clock.advance(1)
        assert peer.closed == [1011] and peer.sent == ["end"]


@pytest.mark.parametrize("notifications", [0, 2])
async def test_commit_notification_required_once(notifications: int) -> None:
    class Faulty(Peer):
        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            assert allowed()
            self.sent.append(frame)
            if len(self.sent) > 1:
                raise ConnectionError
            for _ in range(notifications):
                committed()

    clock, peer = Clock(), Faulty()
    session = make(peer, clock)
    async with session.open():
        session.start(1, done, "stop")
        await settle()
        assert peer.closed == [1011]
        assert peer.sent == ["end"]
        assert not clock.pending


async def test_media_mark_waits_for_drain() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.drained.clear()
    async with session.open():
        first = session.start(1, waiting, "stop")
        stream = session.stream(first, 2)
        assert session.send(stream, PACKET)
        await clock.advance(40_000)
        assert peer.sent == [PACKET] and peer.busy
        assert session.trace.markers["server_socket_write"] is None
        peer.drained.set()
        await settle()
        assert session.trace.markers["server_socket_write"] == 40_001


async def test_opener_in_commit_step() -> None:
    opened: list[Fence] = []

    class Immediate(Peer):
        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            await super().send(frame, allowed, committed)
            if not opened:
                opened.append(session.start(2, done, "stop"))

    clock, peer = Clock(), Immediate()
    session = make(peer, clock)
    async with session.open():
        session.start(1, done, "stop")
        await settle()
        assert peer.sent == ["end", "end"] and len(opened) == 1
        assert not peer.closed


async def test_late_commit_notification_aborts() -> None:
    class Late(Peer):
        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            assert allowed()
            clock.now += 100_000
            committed()

    clock, peer = Clock(), Late()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.cancel(f, "stop")
        await settle()
        assert peer.closed == [1011] and not session.acknowledge(f)
        assert session.trace.counters["timeouts"] == 1


async def test_dispatch_cannot_reopen_before_ack() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    ending = asyncio.Event()
    dispatched: list[int] = []

    async def work(f: Fence) -> str:
        # Wake the reader after group exit is runnable, before terminal commit.
        task = asyncio.current_task()
        assert task is not None
        task.add_done_callback(lambda _: ending.set())
        return "end"

    def dispatch(deadline: int) -> None:
        assert session.trace.markers["server_abort_local_work_stopped"] == 1
        dispatched.append(deadline)
        with pytest.raises(RuntimeError):
            session.start(2, waiting, "stop")

    async with session.open():
        f = session.start(1, work, "stop")
        assert session.on_cancel(f, "asr", dispatch)
        assert session.on_cancel(f, "tts", dispatched.append)
        await ending.wait()
        assert session.peer_cancel(f, "ack")
        assert session.trace.markers["server_abort_local_work_stopped"] == 1
        await settle()
        assert peer.sent == ["ack"] and dispatched == [1_000_000] * 2
        assert session.trace.markers["server_cancel_dispatch_complete"] == 1
        session.start(2, done, "stop")
        await settle()
        assert peer.sent == ["ack", "end"]


@pytest.mark.parametrize("repeat", [False, True])
async def test_owner_cancel_during_disconnect_join(repeat: bool) -> None:
    clock, peer = Clock(), Peer()
    peer.ready.clear()
    session = make(peer, clock)
    stopped: list[int] = []

    async def work(f: Fence) -> str:
        assert session.spawn(f, nested_cleanup(clock, stopped))
        assert session.send(f, "blocked")
        return "end"

    async def owner() -> None:
        async with session.open():
            session.start(1, work, "stop")
            await session.receive()

    task = asyncio.create_task(owner())
    await settle()
    assert peer.busy
    peer.incoming.put_nowait(None)
    await clock.advance(10_000)
    assert peer.closed == [1000] and not task.done()
    task.cancel()
    await clock.advance(9_999)
    assert not task.done()
    if repeat:
        task.cancel()
    await clock.advance(1)
    joined = task.done()
    await clock.advance(300_000)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped == [20_000] and joined
    assert session.trace.markers["server_abort_local_work_stopped"] == 20_001
    assert not clock.pending and not peer.sent


async def test_dispatch_crossing_preserves_cancel_order() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    crossed: list[bool] = []

    def dispatch(deadline: int) -> None:
        crossed.append(session.peer_cancel(f, "cancelled"))

    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.on_cancel(f, "asr", dispatch)
        assert session.send(f, "withdrawn")
        assert session.cancel(f, "cancel")
        await settle()
        assert crossed == [True] and not session.peer_cancel(f, "duplicate")
        assert peer.sent == ["cancel", "cancelled"]
        assert session.acknowledge(f)
        session.start(2, done, "stop")
        await clock.advance(1_000_000)
        assert peer.sent[-1] == "end" and not peer.closed


async def test_abort_starts_all_cleanup_together() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    started: dict[str, int] = {}
    finished: dict[str, int] = {}

    async def cleanup(name: str) -> None:
        started[name] = clock.now
        await clock.delay(20_000)
        finished[name] = clock.now

    async def child(f: Fence) -> None:
        try:
            await waiting(f)
        finally:
            await cleanup("child")

    async def work(f: Fence) -> str:
        assert session.spawn(f, child)
        try:
            return await waiting(f)
        finally:
            await cleanup("parent")

    async with session.open():
        f = session.start(1, work, "stop")
        await settle()
        assert session.peer_cancel(f, "ack")
        await clock.advance(20_000)
        mark = session.trace.markers["server_abort_local_work_stopped"]
        await clock.advance(60_000)
        assert started == {"parent": 0, "child": 0}
        assert finished == {"parent": 20_000, "child": 20_000} and mark == 20_001
        assert session.trace.counters.get("timeouts", 0) == 0
        assert not peer.closed and peer.sent == ["ack"]
        session.start(2, done, "stop")
        await settle()
        assert peer.sent == ["ack", "end"]


@pytest.mark.parametrize("source", ["child", "mailbox"])
async def test_admitted_stream_failure_retires_turn(source: str) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    retired = asyncio.Event()

    def fail() -> None:
        assert session.retire(stream)
        retired.set()
        raise RuntimeError("synthetic")

    async def child(token: Fence) -> None:
        fail()

    async def work(f: Fence) -> str:
        if source == "child":
            assert session.spawn(stream, child)
        else:
            assert session.post(stream, fail)
        await retired.wait()
        return "end"

    async with session.open():
        f = session.start(1, work, "failed")
        stream = session.stream(f, 2)
        await settle()
        assert retired.is_set()
        assert peer.sent == ["failed"]
        assert not session.live(f) and not session.send(stream, "late")
        assert session.acknowledge(f)
        session.start(2, done, "stop")
        await settle()
        assert peer.sent == ["failed", "end"]


async def test_unopened_mailbox_rejects_posts() -> None:
    session = make(Peer(), Clock())
    assert session.mailbox_depth == 0
    assert not session.post(Fence(object(), 1), lambda: pytest.fail("unopened"))


async def test_ready_child_loses_to_abort() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    ready = asyncio.Event()
    resumed = asyncio.Event()

    async def child(f: Fence) -> None:
        await ready.wait()
        resumed.set()

    async def work(f: Fence) -> str:
        assert session.spawn(f, child)
        return await waiting(f)

    async with session.open():
        f = session.start(1, work, "stop")
        await settle()
        ready.set()
        assert session.peer_cancel(f, "ack")
        await settle()
        assert not resumed.is_set() and peer.sent == ["ack"]
