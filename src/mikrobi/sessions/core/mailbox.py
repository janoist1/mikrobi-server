"""Bound the thread-to-loop crossing before posting anything to the loop."""

from asyncio import get_running_loop
from collections import deque
from collections.abc import Callable
from threading import Lock

from mikrobi.metrics.trace import Trace
from mikrobi.sessions.core.ports import Clock, Effect, Fence, Priority

type Entry = tuple[Fence, Effect, int, Priority]


class Mailbox:
    """Pre: bind on owner loop, offer from any thread, effects only on owner.

    Post: bind accounts for pending observations on the prior trace before
    changing tokens. Each purged effect is counted on its original attempt.
    A wake holds no payload.
    Inv: <=32 entries, <=28 ordinary, <=2 health, FIFO within lanes, one wake.
    No callbacks or admission lookups while holding the thread lock.
    """

    def __init__(self, clock: Clock, deliver: Callable[[Fence, Effect], None]) -> None:
        self._clock = clock
        self._loop = get_running_loop()
        self._lock = Lock()
        self._deliver = deliver
        self._controls: deque[Entry] = deque()
        self._ordinary: deque[Entry] = deque()
        self._tokens: tuple[Fence, ...] = ()
        self._epoch: object | None = None
        self._scheduled = False
        self._drops = 0
        self._peak = 0

    @property
    def depth(self) -> int:
        with self._lock:
            return len(self._controls) + len(self._ordinary)

    def bind(self, trace: Trace, *tokens: Fence) -> None:
        with self._lock:
            if self._tokens:
                self._sample(0)
            self._tokens = tokens
            if tokens:
                self._epoch = tokens[0].epoch
            old = (self._controls, self._ordinary)
            self._controls, self._ordinary = deque(), deque()
            for source, target in zip(old, (self._controls, self._ordinary), strict=True):
                for item in source:
                    if item[0] in tokens:
                        target.append(item)
                    else:
                        item[0].discarded()
            self._trace = trace

    def offer(self, fence: Fence, effect: Effect, priority: Priority) -> bool:
        with self._lock:
            if fence not in self._tokens:
                if fence.epoch is self._epoch:
                    fence.discarded()
                return False
            urgent = priority in (Priority.CLOSE, Priority.HEALTH, Priority.CANCEL)
            size = len(self._controls) + len(self._ordinary)
            if (
                size == 32
                or (not urgent and len(self._ordinary) == 28)
                or (
                    priority == Priority.HEALTH
                    and sum(e[3] == priority for e in self._controls) >= 2
                )
            ):
                self._drops += 1
                return False
            lane = self._controls if urgent else self._ordinary
            lane.append((fence, effect, self._clock.now, priority))
            self._peak = max(size + 1, self._peak)
            if not self._scheduled:
                self._scheduled = True
                self._loop.call_soon_threadsafe(self._take)
            return True

    def _sample(self, age: int) -> None:
        if self._peak or age:
            self._trace.queue(self._peak, age)
        # A rebind or control pop can reset the peak while the data lane stays full.
        if self._drops or self._peak:
            self._trace.increment("drops", self._drops)
            self._peak = self._drops = 0

    def _take(self) -> None:
        with self._lock:
            lane = self._controls or self._ordinary
            if not lane:
                self._scheduled = False
                return
            fence, effect, at, _ = lane.popleft()
            self._sample(self._clock.now - at)
            self._scheduled = bool(self._controls or self._ordinary)
            if self._scheduled:
                self._loop.call_soon(self._take)
        self._deliver(fence, effect)
