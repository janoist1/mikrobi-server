"""Synthetic transport and cooperative turn fixtures on one virtual timeline."""

import asyncio
from collections.abc import Callable
from threading import Thread

import pytest

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal, Scope, SimPrincipal
from mikrobi.metrics.trace import Trace
from mikrobi.sessions.core.mailbox import Mailbox
from mikrobi.sessions.core.ports import Fence, Frame, Priority
from mikrobi.sessions.core.session import Session
from tests.harness.clock import Clock, settle

pytestmark = pytest.mark.asyncio
PACKET = bytes(17)


class Peer:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[Frame | None] = asyncio.Queue()
        self.sent: list[Frame] = []
        self.closed: list[int] = []
        self.drained = asyncio.Event()
        self.drained.set()
        self.ready = asyncio.Event()
        self.ready.set()
        self.busy = False
        self.current = True

    async def receive(self) -> Frame:
        frame = await self.incoming.get()
        if frame is None:
            raise EOFError
        return frame

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        assert not self.busy
        self.busy = True
        try:
            await self.ready.wait()
            if not allowed():
                raise ConnectionError
            self.sent.append(frame)
            committed()
            await self.drained.wait()
        finally:
            self.busy = False

    def abort(self, code: int) -> None:
        self.closed.append(code)
        self.drained.set()
        self.ready.set()
        self.incoming.put_nowait(None)


def make(peer: Peer, clock: Clock, *, demo: bool = False, ms: int = 20) -> Session:
    principal = SimPrincipal(Scope("p", "d", "s", 1), frozenset())
    admission = Admission(DemoPrincipal() if demo else principal)
    return Session(peer, clock, admission, lambda a: a is admission and peer.current, ms, 512)


async def waiting(fence: Fence) -> str:
    await asyncio.Event().wait()
    return "end"


async def done(fence: Fence) -> str:
    return "end"


async def test_churn_joins_nested_children() -> None:
    initial = asyncio.all_tasks()
    clock = Clock()
    stopped: list[int] = []
    for i in range(100):
        peer = Peer()
        session = make(peer, clock)

        async def nested(f: Fence, index: int = i) -> None:
            try:
                await waiting(f)
            finally:
                stopped.append(index)

        async def parent(f: Fence, owner: Session = session) -> str:
            assert owner.spawn(f, nested)
            return "end"

        async with session.open():
            f = session.start(1, parent, "cancel")
            await settle()
            assert not peer.sent
            assert session.peer_cancel(f, "ack")
            await settle()
            assert peer.sent == ["ack"]
            assert stopped == list(range(i + 1))
            assert session.trace.markers["server_abort_local_work_stopped"] == 1
        assert asyncio.all_tasks() == initial
        assert clock.pending == 0


async def test_deadline_normal() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "cancel")
        assert session.send(f, "blocked")
        await clock.advance(229_999)
        assert not peer.closed and peer.busy
        await clock.advance(1)
        assert peer.closed == [1011]
        assert not peer.sent and not session.live(f)
        assert session.trace.counters["timeouts"] == 1


async def test_blocked_media_abort() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "cancel")
        stream = session.stream(f, 2)
        assert session.send(stream, PACKET)
        await clock.advance(40_000)
        assert peer.busy
        assert session.peer_cancel(f, "ack")
        assert not session.live(stream)
        await clock.advance(100_000)
        assert peer.closed == [1011] and not peer.sent
        assert session.trace.markers["server_socket_write"] is None


async def test_cancel_deadline_from_receipt() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "cancel")
        assert session.peer_cancel(f, "ack")
        clock.now += 60_000  # Loop stalls before the writer starts.
        await clock.advance(19_999)
        assert not peer.closed
        await clock.advance(1)
        assert peer.closed == [1011] and not peer.sent
        assert session.trace.markers["server_abort_received"] == 1


async def test_crossed_cancel_and_settlement() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "cancel")
        assert session.send(f, "obsolete")
        assert session.cancel(f, "stop")
        assert not session.cancel(f, "again")
        assert session.peer_cancel(f, "ack")
        assert not session.peer_cancel(f, "again")
        assert not session.acknowledge(f)  # Not written yet.
        await settle()
        assert peer.sent == ["stop", "ack"]
        with pytest.raises(RuntimeError):
            session.start(2, done, "cancel")
        assert session.acknowledge(f)
        assert not session.acknowledge(f)
        g = session.start(2, done, "cancel")
        await clock.advance(1_000_000)
        assert not session.peer_cancel(f, "old")
        assert session.peer_cancel(g, "crossed")
        await settle()
        assert peer.sent == ["stop", "ack", "end", "crossed"]
        assert not peer.closed


async def test_ack_timeout_from_commit() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.cancel(f, "stop")
        await clock.advance(70_000)
        peer.ready.set()
        await clock.advance(999_999)
        assert peer.sent == ["stop"] and not peer.closed
        await clock.advance(1)
        assert peer.closed == [1011] and not session.acknowledge(f)
        assert session.trace.counters["timeouts"] == 1


async def test_fault_fences_before_reuse() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    cleanup: list[bool] = []

    async def slow(f: Fence) -> None:
        try:
            await waiting(f)
        finally:
            cleanup.append(session.send(f, "late"))
            await clock.delay(5_000)

    async def fail(f: Fence) -> None:
        raise ValueError("synthetic")

    async def run(f: Fence) -> str:
        assert session.spawn(f, slow)
        assert session.spawn(f, fail)
        return "end"

    async with session.open():
        f = session.start(1, run, "failed")
        await settle()
        assert cleanup == [False]
        assert peer.sent == ["failed"] and session.acknowledge(f)
        assert session.trace.markers["server_abort_local_work_stopped"] is None
        try:
            session.start(2, done, "cancel")
        except RuntimeError:
            refused = True
        else:
            refused = False
        await clock.advance(5_000)
        assert refused
        assert session.trace.markers["server_abort_local_work_stopped"] == 5001
        session.start(2, done, "cancel")
        await settle()
        assert peer.sent == ["failed", "end"]


async def test_replacement_at_commit() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        assert session.send(f, "held")
        await settle()
        assert peer.busy
        peer.current = False
        peer.ready.set()
        await settle()
        assert peer.closed == [1008] and not peer.sent
        assert not session.live(f)


async def test_replacement_on_read() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        peer.incoming.put_nowait("first")
        assert await session.receive() == "first"
        reader = asyncio.create_task(session.receive())
        await settle()
        peer.current = False
        peer.incoming.put_nowait("late")
        with pytest.raises(EOFError):
            await reader
        assert peer.closed == [1008]


async def test_eof_and_no_reopen() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "stop")
        peer.incoming.put_nowait(None)
        with pytest.raises(EOFError):
            await session.receive()
        assert not session.send(f, "late")
        assert not session.post(f, lambda: None)
    with pytest.raises(RuntimeError):
        async with session.open():
            pytest.fail("reopened")


async def test_mailbox_thread_flood_and_fence() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    accepted: list[bool] = []
    observed: list[int] = []

    def flood() -> None:
        for _ in range(100):
            accepted.append(session.post(f, lambda: observed.append(1)))

    async with session.open():
        f = session.start(1, waiting, "stop")
        thread = Thread(target=flood)
        thread.start()
        thread.join()
        assert accepted == [True] * 28 + [False] * 72
        for control in (Priority.HEALTH, Priority.CLOSE, Priority.HEALTH, Priority.CANCEL):
            assert session.post(f, lambda: observed.append(2), control)
        assert session.mailbox_depth == 32
        assert not session.post(f, lambda: None, Priority.CANCEL)
        await settle()
        assert observed == [2] * 4 + [1] * 28
        assert session.mailbox_depth == 0
        assert session.trace.counters["queue_high_water"] == 32
        assert session.trace.counters["drops"] == 73
        assert session.post(f, lambda: observed.append(3))
        assert session.peer_cancel(f, "ack")
        assert not session.post(f, lambda: observed.append(4))
        await settle()
        assert len(observed) == 32
        assert peer.sent == ["ack"]


async def test_scope_and_stream_isolation() -> None:
    clock, peer = Clock(), Peer()
    session, demo = make(peer, clock), make(Peer(), clock, demo=True)
    async with session.open(), demo.open():
        f = session.start(1, waiting, "stop")
        other = demo.start(1, waiting, "stop")
        assert not session.send(other, "foreign") and not demo.cancel(f, "wrong")
        assert not session.post(other, lambda: pytest.fail("crossed"))
        assert not session.live(Fence(f.epoch, 1))
        assert not session.live(Fence(other.epoch, 1))
        filler = session.stream(f, 2)
        assert session.send(filler, PACKET, Priority.FILLER)
        assert not session.retire(filler)
        await settle()
        assert session.trace.markers["server_socket_write"] is None
        assert session.retire(filler)
        answer = session.stream(f, 4)
        assert not session.send(filler, PACKET)
        assert not session.mark(filler, "server_first_opus")

        async def late(_: Fence) -> None:
            pytest.fail("stale child started")

        assert not session.spawn(filler, late)
        assert not session.retire(filler)
        assert session.send(answer, PACKET)
        await settle()
        assert peer.sent == [PACKET, PACKET]
        assert session.trace.markers["server_socket_write"] == 1


@pytest.mark.parametrize(("ms", "capacity"), [(20, 20), (40, 10), (60, 6)])
async def test_output_limits_and_priority(ms: int, capacity: int) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock, ms=ms)
    async with session.open():
        f = session.start(1, waiting, "cancel")
        stream = session.stream(f, 2)
        assert not session.send(f, PACKET)
        assert not session.send(stream, bytes(529))
        assert session.send(f, "begin")
        for _ in range(capacity):
            assert session.send(stream, bytes(528))
        assert not session.send(stream, PACKET)
        assert session.send(f, "end-media")
        assert session.send(f, "health", Priority.HEALTH)
        assert session.output_depth == capacity + 3
        await settle()
        assert peer.sent == ["health", "begin", *([bytes(528)] * capacity), "end-media"]
        assert session.output_depth == 0
        assert session.trace.counters["drops"] >= 1


async def test_parent_and_child_both_waiting() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    finished: list[str] = []

    async def child(f: Fence) -> None:
        try:
            await clock.delay(500_000)
        finally:
            finished.append("child")

    async def parent(f: Fence) -> str:
        assert session.spawn(f, child)
        try:
            return await waiting(f)
        finally:
            finished.append("parent")

    async with session.open():
        f = session.start(1, parent, "cancel")
        await settle()
        assert session.peer_cancel(f, "ack")
        await settle()
        stopped = finished.copy()
        await clock.advance(500_000)
        assert stopped == ["parent", "child"]
        assert peer.sent == ["ack"]


async def test_control_reserve_and_purge_at_capacity() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "cancel")
        assert not session.send(f, "x" * 8193)
        assert not session.send(f, "cancel", Priority.CANCEL)
        for _ in range(28):
            assert session.send(f, "data")
        assert not session.send(f, "more")
        for _ in range(2):
            assert session.send(f, "health", Priority.HEALTH)
        assert not session.send(f, "more", Priority.HEALTH)
        assert session.output_depth == 30
        assert session.peer_cancel(f, "ack")
        assert session.output_depth == 1
        await settle()
        assert peer.sent == ["ack"]


async def test_full_fifo_still_ends_in_order() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    async def full(f: Fence) -> str:
        for i in range(28):
            assert session.send(f, str(i))
        return "end"

    async with session.open():
        session.start(1, full, "cancel")
        await settle()
        assert peer.sent == [*map(str, range(28)), "end"]


async def test_dispatch_fault_and_callback_failure() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)

    def fail(*args: int) -> None:
        raise ValueError("synthetic")

    async with session.open():
        f = session.start(1, waiting, "cancel")
        assert session.on_cancel(f, "asr", fail)
        assert session.on_cancel(f, "model", lambda _: None)
        assert session.post(f, fail)
        await settle()
        assert peer.sent == ["cancel"]
        marks = session.trace.markers
        assert marks["server_asr_cancel_dispatched"] is None
        assert marks["server_model_cancel_dispatched"] == 1
        assert marks["server_cancel_dispatch_complete"] is None
        clock.now = 1_000_000
        assert not session.acknowledge(f)
        await settle()
        assert peer.closed == [1011]
        assert session.trace.counters.get("timeouts") == 1


async def test_replaced_before_work_or_callback() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    observed: list[int] = []

    async def run(f: Fence) -> str:
        observed.append(1)
        return "end"

    async with session.open():
        f = session.start(1, run, "stop")
        assert session.post(f, lambda: observed.append(2))
        peer.current = False
        await settle()
        assert peer.closed == [1008] and not observed
        with pytest.raises(EOFError):
            await session.receive()


async def test_reader_exclusion() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        reader = asyncio.create_task(session.receive())
        await settle()
        with pytest.raises(RuntimeError):
            await session.receive()
        session.close()
        with pytest.raises(EOFError):
            await reader


async def test_expired_before_pump_and_invalid_limits() -> None:
    clock, peer = Clock(), Peer()
    with pytest.raises(ValueError):
        make(peer, clock, ms=50)
    session = make(peer, clock)
    async with session.open():
        f = session.start(1, waiting, "cancel")
        session.stream(f, 2)
        with pytest.raises(RuntimeError):
            session.stream(f, 4)
        assert session.peer_cancel(f, "ack")
        clock.now = 100_000
        await settle()
        assert not peer.sent and peer.closed == [1011]


async def test_socket_failure_is_terminal() -> None:
    class Broken(Peer):
        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            raise ConnectionError

    clock, peer = Clock(), Broken()
    session = make(peer, clock)
    async with session.open():
        session.start(1, done, "cancel")
        await settle()
        assert peer.closed == [1011] and not peer.sent


@pytest.mark.parametrize("handoff", ["stream", "health"])
async def test_overflow_stays_with_turn(handoff: str) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    rejected: list[bool] = []

    def overflow() -> None:
        for _ in range(5):
            rejected.append(not session.post(first, lambda: None))

    def overflow_then_cancel() -> None:
        worker = Thread(target=overflow)
        worker.start()
        worker.join()
        session.peer_cancel(first, "ack")

    async with session.open():
        first = session.start(1, waiting, "stop")
        for _ in range(28):
            assert session.post(first, lambda: pytest.fail("purged callback"))
        original = session.trace
        if handoff == "stream":
            session.stream(first, 2)
            overflow_then_cancel()
        else:
            assert session.post(first, overflow_then_cancel, Priority.HEALTH)
        await settle()
        assert peer.sent == ["ack"] and rejected == [True] * 5
        second = session.start(2, waiting, "stop")
        assert session.post(second, lambda: None)
        await settle()
        assert (original.counters.get("drops", 0), session.trace.counters.get("drops", 0)) == (5, 0)


async def test_rebind_accounts_before_trace_switch() -> None:
    clock = Clock()
    old, new = Trace(clock), Trace(clock)
    mailbox = Mailbox(clock, lambda _, effect: effect())
    first = Fence(object(), 1)
    mailbox.bind(old, first)
    for _ in range(28):
        assert mailbox.offer(first, lambda: pytest.fail("retired"), Priority.NORMAL)
    assert not mailbox.offer(first, lambda: None, Priority.NORMAL)
    mailbox.bind(new, Fence(first.epoch, 2))
    await settle()
    assert old.counters["queue_high_water"] == 28 and old.counters["drops"] == 1
    assert new.counters == {}


@pytest.mark.parametrize("success", [True, False])
async def test_completion_during_dispatch_is_provisional(success: bool) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    observed: list[int | None] = []

    def report() -> None:
        assert hook is not None
        hook.post_cancel(f, "completed")
        observed.append(session.trace.markers.get("server_asr_cancel_completed"))

    def dispatch(deadline: int) -> None:
        worker = Thread(target=report)
        worker.start()
        worker.join()
        if not success:
            raise RuntimeError

    async with session.open():
        f = session.start(1, waiting, "stop")
        hook = session.on_cancel(f, "asr", dispatch)
        assert hook and session.peer_cancel(f, "ack")
        marks = session.trace.markers
        assert marks["server_asr_cancel_completed"] == (1 if success else None)
        assert marks["server_asr_cancel_dispatched"] == (1 if success else None)
        assert observed == [None]
        assert not hook.post_cancel(f, "completed")
