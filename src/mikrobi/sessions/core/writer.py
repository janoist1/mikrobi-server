"""One FIFO for dependent controls and audio, with reserved independent controls."""

from asyncio import CancelledError, Event, TaskGroup
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.metrics.trace import Trace
from mikrobi.sessions.core.ports import Clock, Fence, Frame, Priority, Socket

WRITE_US = 250_000
ABORT_US = 100_000


@dataclass(frozen=True, slots=True, repr=False)
class Write:
    fence: Fence
    frame: Frame
    priority: Priority
    queued: int
    request: bool = False


class Writer:
    """Pre: one loop, one run. Only the owner queues or invalidates writes.

    Post: on commit notify owner exactly once. On ambiguity abort without retry.
    Inv: head stays charged until commit. Drain is serialized. At most 20 packets / 400 ms and
    28 ordinary entries. Health may pass ordinary output. Cancellation always
    has room after purge, including a crossed acknowledgement.
    """

    def __init__(
        self,
        socket: Socket,
        clock: Clock,
        ms: int,
        max_payload: int,
        check: Callable[[], bool],
        close: Callable[[int], None],
        committed: Callable[[Write], None],
    ) -> None:
        if ms not in (20, 40, 60) or not 512 <= max_payload <= 1275:
            raise ValueError("invalid media limits")
        self._socket = socket
        self._clock = clock
        self._limit = 400 // ms
        self._max = 16 + max_payload
        self._check = check
        self._close = close
        self._committed = committed
        self._ready = Event()
        self._fast: deque[Write] = deque()
        self._fifo: deque[Write] = deque()
        self._sending: Write | None = None

    @property
    def depth(self) -> int:
        return len(self._fast) + len(self._fifo)

    def pending(self, token: Fence) -> bool:
        return any(w.fence is token for w in (*self._fast, *self._fifo))

    def put(self, item: Write, trace: Trace) -> bool:
        frame, priority = item.frame, item.priority
        if isinstance(frame, bytes):
            if (
                item.fence.stream is None
                or not 16 < len(frame) <= self._max
                or priority not in (Priority.NORMAL, Priority.FILLER)
            ):
                return False
            if sum(isinstance(w.frame, bytes) for w in self._fifo) >= self._limit:
                trace.increment("drops")
                return False
        elif len(frame.encode()) > 8192:
            return False
        fast = priority in (Priority.CANCEL, Priority.HEALTH)
        if self.depth >= 32 or (not fast and priority != Priority.CLOSE and len(self._fifo) >= 28):
            trace.increment("drops")
            return False
        self._trace = trace
        (self._fast if fast else self._fifo).append(item)
        trace.queue(self.depth, 0)
        self._ready.set()
        return True

    def purge(self) -> bool:
        """Withdraw normal writes. False means an old send needs transport abort."""
        self._fifo.clear()
        self._fast.clear()
        return self._sending is None

    def clear(self) -> None:
        self._fifo.clear()
        self._fast.clear()
        self._ready.set()

    async def run(self, group: TaskGroup) -> None:
        while self._check():
            await self._ready.wait()
            self._ready.clear()
            while self._check() and self.depth:
                lane = self._fast or self._fifo
                item = lane[0]
                # A new turn may submit output while the previous terminal drains.
                trace = self._trace
                self._sending = item
                try:
                    if not await self._write(lane, group, trace) or not self._check():
                        return
                except (Exception, CancelledError):
                    if self._check():
                        self._close(1011)
                    return
                finally:
                    self._sending = None
                if isinstance(item.frame, bytes) and item.priority == Priority.NORMAL:
                    trace.mark("server_socket_write")
                if item.priority == Priority.CLOSE and "server_output_drained" in trace.markers:
                    trace.mark("server_output_drained")

    def _within_budget(self, deadline: int, trace: Trace) -> bool:
        if not self._check():
            return False
        if self._clock.now >= deadline:
            trace.increment("timeouts")
            self._close(1011)
            return False
        return True

    async def _write(self, lane: deque[Write], group: TaskGroup, trace: Trace) -> bool:
        item = lane[0]
        now = self._clock.now
        trace.queue(self.depth, now - item.queued)
        deadline = now + WRITE_US
        commit_by = item.queued + ABORT_US if item.priority == Priority.CANCEL else deadline

        def allowed() -> bool:
            return self._sending is item and self._within_budget(commit_by, trace)

        def committed() -> None:
            if self._sending is not item or not self._check():
                raise ConnectionError
            lane.popleft()
            self._sending = None
            self._committed(item)

        async def expire() -> None:
            await self._clock.delay(max(0, deadline - self._clock.now))
            self._within_budget(deadline, trace)

        if not allowed():
            return False
        timer = group.create_task(expire())
        try:
            await self._socket.send(item.frame, allowed, committed)
            if self._sending is item:
                raise ConnectionError
            return self._within_budget(deadline, trace)
        finally:
            timer.cancel()
