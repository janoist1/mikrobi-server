"""One bounded window per direction for memory and WSS. Observe actual commits."""

import asyncio
import json
from collections.abc import Awaitable
from contextvars import ContextVar
from dataclasses import dataclass, field

from tests.harness.contracts import Frame, Port
from tests.harness.fixtures import Run
from tests.harness.trace import Trace


@dataclass
class Lane:
    """Pre: serial writer. Post: credits return on read, including aborted sends.

    Inv: at most eight in flight and one blocked producer. Device stall
    withholds admission before a message becomes visible to either peer.
    """

    credit: asyncio.BoundedSemaphore = field(default_factory=lambda: asyncio.BoundedSemaphore(8))
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    pending: int = 0
    reader: asyncio.Task[object] | None = None
    writing: bool = False
    closing: bool = False
    closed: bool = False
    eof: bool = False

    def __post_init__(self) -> None:
        self.ready.set()


def kind(frame: Frame) -> str:
    return "media" if isinstance(frame, bytes) else str(json.loads(frame)["type"])


class Observation:
    def __init__(self, run: Run):
        self.run = run
        self.up, self.down = Lane(), Lane()
        self.progress = asyncio.Event()
        self.trace = run.trace
        self.fenced = False
        self.goodbye = False
        self.violation = ""
        self.owner: ContextVar[str] = ContextVar("harness endpoint")
        self.session_tasks: set[asyncio.Task[object]] = set()
        self.after_stop: set[asyncio.Task[object]] | None = None

    def tasks(self, role: str | None = None) -> set[asyncio.Task[object]]:
        return {
            task
            for task in asyncio.all_tasks()
            if (owner := task.get_context().get(self.owner)) and (role is None or role == owner)
        }

    def created(self, task: asyncio.Task[object]) -> None:
        # Keep even children that finish between two pump observations.
        if self.after_stop is not None and self.owner.get(None) == "S":
            self.after_stop.add(task)

    def turn_tasks(self) -> set[asyncio.Task[object]]:
        tasks = self.tasks("S") - self.session_tasks
        if self.after_stop is not None:
            tasks.update(self.after_stop)
        return tasks

    def reads(self, task: asyncio.Task[object]) -> None:
        """Whoever waits for the next message belongs to the session, also when it is done."""
        self.session_tasks.add(task)
        if self.after_stop is not None:
            self.after_stop.discard(task)

    def report(self, turn: int, stage: str, value: int) -> None:
        """A stop report is synchronous. The session may already be awaiting input."""
        if stage == "server_abort_local_work_stopped":
            assert not self.turn_tasks(), "turn task still alive"
            marks = self.trace.server
            assert "server_abort_received" in marks and not self.run.active, "invalid stop report"
            assert marks["server_workers_reclaimed"] <= value == self.run.clock.now + 1, (
                "invalid stop stamp"
            )
            self.trace.mark(stage)
            if not self.up.eof:
                self.after_stop = set()
        self.run.report(turn, stage, value)

    def check_stopped(self) -> None:
        if self.after_stop is not None:
            assert not self.turn_tasks(), "turn task after stop"

    def io(self) -> Awaitable[object] | None:
        """A socket delivery already in progress precedes the next virtual timer."""
        self.check_stopped()
        for lane, peer in ((self.up, self.down), (self.down, self.up)):
            # An early WSS close may itself need the peer's next virtual wakeup.
            handshake = lane.closing and (lane.eof or peer.closed)
            if handshake or (lane.reader and (lane.pending or (lane.closed and not lane.eof))):
                self.progress.clear()
                return self.progress.wait()
        return None

    def check_send(self, role: str) -> None:
        if self.goodbye or (self.fenced and role == "S"):
            self.violation = "FEN-1: output after fence"
            raise AssertionError(self.violation)

    def sent(self, role: str, name: str) -> None:
        self.run.trace.wire.append(f"{role}.{name}")
        if name == "goodbye":
            self.goodbye = True
        if name == "cancelled":
            self.trace.ack_at = self.run.clock.now + 1
        if role == "S":
            if name in ("cancel", "cancelled"):
                self.fenced = True
            if name == "media":
                self.trace.first("server_socket_write")
                self.trace.first("server_workers_reclaimed")

    def received(self, name: str) -> None:
        if name == "listen_open":
            self.check_stopped()
            self.after_stop = None
            self.session_tasks = self.tasks("S")
        elif name == "media":
            self.trace.first("server_packet_received")
        elif name == "listen_close":
            self.trace.mark("server_endpoint_decided")
        elif name == "playout":
            self.trace.first("server_output_drained")
        elif name == "cancel":
            self.trace.mark("server_abort_received")


class ObservedPort:
    def __init__(self, raw: Port, watch: Observation, role: str):
        self.raw, self.watch, self.role = raw, watch, role
        self.outgoing, self.incoming = (
            (watch.up, watch.down) if role == "D" else (watch.down, watch.up)
        )

    async def send(self, frame: Frame) -> None:
        lane = self.outgoing
        if lane.writing:
            self.watch.violation = "writer bound exceeded"
            raise AssertionError(self.watch.violation)
        if lane.closed:
            raise EOFError
        lane.writing = True
        try:
            name = kind(frame)
            trace = self.watch.trace
            if self.role == "S" and name in ("cancel", "cancelled"):
                trace.first("server_abort_turn_fenced")
            if self.role == "S" and name == "cancel":
                lane.ready.set()
            if name == "media" and not lane.ready.is_set():
                await self._blocked(trace)
            await lane.credit.acquire()
            lane.pending += 1
            trace.high_water = max(trace.high_water, lane.pending)
            try:
                self.watch.check_send(self.role)
                await self.raw.send(frame)
                self.watch.sent(self.role, name)
            except BaseException:
                lane.pending -= 1
                lane.credit.release()
                raise
        finally:
            lane.writing = False
            self.watch.progress.set()

    async def _blocked(self, trace: Trace) -> None:
        start = trace.clock.now
        try:
            await self.outgoing.ready.wait()
        except asyncio.CancelledError:
            trace.queued += 1
            trace.blocked_us = trace.clock.now - start
            trace.mark("server_abort_received", "server_abort_output_dropped")
            writer = asyncio.current_task()
            assert writer
            writer.add_done_callback(lambda _: trace.mark("server_workers_reclaimed"))
            raise

    async def receive(self) -> Frame:
        lane = self.incoming
        assert lane.reader is None, "overlapping reads"
        lane.reader = asyncio.current_task()
        if self.role == "S" and lane.reader is not None:
            self.watch.reads(lane.reader)
        try:
            frame = await self.raw.receive()
            lane.pending -= 1
            lane.credit.release()
            if self.role == "S":
                self.watch.received(kind(frame))
            return frame
        except EOFError:
            lane.eof = True
            if self.role == "S":
                self.watch.check_stopped()
                self.watch.after_stop = None
                if not self.watch.goodbye:
                    self.watch.trace.loss = True
                    self.watch.trace.first("server_abort_received")
            raise
        finally:
            lane.reader = None
            self.watch.progress.set()

    async def close(self) -> None:
        lane = self.outgoing
        if not lane.closed:
            lane.closed = lane.closing = True
            try:
                await self.raw.close()
            finally:
                lane.closing = False
                self.watch.progress.set()
