"""Races at ownership boundaries, including equality with deadlines."""

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.sessions.core.ports import Fence, Priority
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import Peer, done, make, waiting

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
        await clock.advance(99_999)
        assert peer.sent == ["ack"] and not finished
        await clock.advance(1)
        stopped = session.trace.markers["server_abort_local_work_stopped"]
        await clock.advance(100_000)
        assert finished == [100_042] and stopped == 100_043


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
                    ok = ok and (action == 1 or len(pending) < 28)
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
