"""One FIFO for dependent controls and audio, with reserved independent controls."""

from asyncio import CancelledError, Event, TaskGroup
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.metrics.trace import Trace
from mikrobi.sessions.core.ports import Clock, Fence, Frame, Priority, Socket

WRITE_US = 250_000
ABORT_US = 100_000
# Leave room for loop lag and transport abort before the FEN-7 limit.
WAKE_MARGIN_US = 20_000
CUTOFF_US = ABORT_US - WAKE_MARGIN_US


@dataclass(eq=False, slots=True, repr=False)
class Write:
    fence: Fence
    frame: Frame
    priority: Priority
    queued: int
    trace: Trace
    request: bool = False
    receipt: Event | None = None
    committed: bool = False


class Writer:
    """Pre: one loop, one run. Only the owner queues or invalidates writes.

    Post: on commit notify owner exactly once. On ambiguity abort without retry.
    Inv: head stays charged until commit. Drain is serialized. At most 20 packets / 400 ms and
    28 ordinary entries and two health entries. Purge preserves session controls
    and resolves withdrawn receipts. Two slots remain for crossing controls.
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
        self._draining: Fence | None = None

    @property
    def depth(self) -> int:
        return len(self._fast) + len(self._fifo)

    def pending(self, token: Fence) -> bool:
        return self._draining is token or any(w.fence is token for w in (*self._fast, *self._fifo))

    def put(self, item: Write) -> bool:
        frame, priority, trace = item.frame, item.priority, item.trace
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
        if (
            self.depth >= 32
            or (
                priority == Priority.HEALTH and sum(w.priority == priority for w in self._fast) >= 2
            )
            or (not fast and priority != Priority.CLOSE and len(self._fifo) >= 28)
        ):
            trace.increment("drops")
            return False
        (self._fast if fast else self._fifo).append(item)
        trace.queue(self.depth, 0)
        self._ready.set()
        return True

    def purge(self) -> bool:
        """Only an uncommitted turn write in progress requires an immediate abort."""
        self._withdraw(turn_only=True)
        return self._sending is None or self._sending.fence.turn == 0

    def _withdraw(self, *, turn_only: bool) -> None:
        for lane in (self._fifo, self._fast):
            for item in tuple(lane):
                if turn_only and item.fence.turn == 0:
                    continue
                lane.remove(item)
                if item.receipt is not None:
                    item.receipt.set()

    def clear(self) -> None:
        self._withdraw(turn_only=False)
        self._ready.set()

    async def run(self, group: TaskGroup) -> None:
        while self._check():
            await self._ready.wait()
            self._ready.clear()
            while self._check() and self.depth:
                lane = self._fast or self._fifo
                item = lane[0]
                # A new turn may submit output while the previous terminal drains.
                trace = item.trace
                if item.priority == Priority.CLOSE:
                    trace.finish_output()
                self._sending = item
                self._draining = item.fence
                try:
                    if not await self._write(lane, group, trace) or not self._check():
                        return
                except (Exception, CancelledError):
                    if self._check():
                        self._close(1011)
                    return
                finally:
                    self._sending = None
                    self._draining = None
                if isinstance(item.frame, bytes) and item.priority == Priority.NORMAL:
                    trace.media_written()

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
        commit_by = item.queued + CUTOFF_US if item.priority == Priority.CANCEL else deadline

        def allowed() -> bool:
            return self._sending is item and self._within_budget(commit_by, trace)

        def committed() -> None:
            if not allowed():
                raise ConnectionError
            lane.popleft()
            self._sending = None
            item.committed = True
            if item.receipt is not None:
                item.receipt.set()
            self._committed(item)

        async def expire() -> None:
            # An early wake must not disarm the only timer on a stalled drain.
            while (remaining := deadline - self._clock.now) > 0:
                await self._clock.delay(remaining)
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
