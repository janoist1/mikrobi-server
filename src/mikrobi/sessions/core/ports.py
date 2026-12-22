"""Transport, turn and worker ownership contracts."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from mikrobi.metrics.trace import Trace

type Frame = str | bytes
type Effect = Callable[[], None]
type Child = Callable[[Fence], Coroutine[Any, Any, None]]


class Clock(Protocol):
    """One monotonic instance. delay waits relative microseconds and is cancellable."""

    @property
    def now(self) -> int:
        """Return whole microseconds from the local origin."""
        ...

    async def delay(self, us: int) -> None:
        """Suspend for at least us microseconds. Zero yields one scheduling turn."""
        ...


async def wait_until(clock: Clock, deadline: int) -> None:
    """Rearm an early wake against the original deadline."""
    while (remaining := deadline - clock.now) > 0:
        await clock.delay(remaining)


class Socket(Protocol):
    """One reader and writer. EOF raises EOFError. Abort synchronously stops both.

    After any suspension check allowed immediately before irrevocable commit.
    Notify committed exactly once, synchronously when the socket takes the
    frame, before yielding to drain. Return after successful drain. Never
    commit after abort or a failed check.
    """

    async def receive(self) -> Frame:
        """Read one complete message or raise EOFError."""
        ...

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        """Check allowed, write and notify in one loop step, then drain."""
        ...

    def abort(self, code: int) -> None:
        """Invalidate pending writes and wake the reader."""
        ...


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Fence:
    """Identity token. Copies, other sockets and retired streams never authorize work."""

    epoch: object
    turn: int
    stream: int | None = None
    # Attribute late refusals to the original attempt without a session history.
    _trace: Trace | None = None

    def discarded(self, *, output: bool = False) -> None:
        if self._trace is not None:
            self._trace.increment("stale_outputs" if output else "stale_effects")


class Priority(Enum):
    NORMAL = "normal"
    FILLER = "filler"
    HEALTH = "health"
    CANCEL = "cancel"
    CLOSE = "close"


class Outbound(Protocol):
    def send(self, fence: Fence, frame: Frame, priority: Priority = Priority.NORMAL) -> bool:
        """Return False on backpressure or stale ownership."""
        ...


class TurnWork(Protocol):
    """Return a terminal control only after output is ready to end.

    Turn work and children never block the loop or suppress cancellation.
    After cancellation allow at most two nested cancellable cleanup awaits, each
    of which ends in one ready pass: a timer, event, lock or plain future.
    Never await a gather or a TaskGroup in a cleanup. Work that is inside a
    TaskGroup at the abort has no cleanup await at all, neither in its body nor
    in a child: leaving the group takes those passes.
    Cleanup is interrupted at 20 ms. With up to 20 ms wake lag and 10 ms per
    ready pass, that leaves six passes for the timer's task, unwind and join.
    Use SV-052 containment for blocking or deeper teardown. Work that is still
    unfinished at 30 ms is counted as one timeout and closes the socket with
    1011. The interrupt's timer sees it, so with wake lag it may be seen up to
    20 ms later, and work that ended before that keeps the socket. A turn that
    held a worker lease at the abort gets until 60 ms, because its exit must be
    observed. If every exit was seen by then, the join still gets its
    three ready passes, none of which starts past the limit. All end the socket
    by 100 ms, or by the end of a pass that began before it. The peer keeps its
    acknowledgement window only if local work ended first. All effects stay
    fenced. Record actual join time even if it exceeds 100 ms.
    """

    async def __call__(self, fence: Fence, /) -> str:
        """Return the encoded terminal control on success."""
        ...


class WorkerLease(Protocol):
    """Cancel is synchronous and idempotent. Local work ends by the absolute deadline.

    The worker owner releases capacity only after actual exit, including on timeout.
    """

    def cancel(self, deadline_us: int) -> None:
        """Dispatch cancellation without awaiting teardown."""
        ...

    async def join(self) -> None:
        """Return after the worker's exit was observed or its dispatch withdrawn.

        Raise TimeoutError once the caller's wait reached the lease's limit.
        That says nothing about the worker, which may still run and still owns
        its resources and its slot. Any failure has already fenced the turn.
        """
        ...


class WorkerAdmission(Protocol):
    """Atomically reserve and submit live work or return None without starting it."""

    def try_acquire(self, fence: Fence, deadline_us: int, work: Effect) -> WorkerLease | None:
        """Return the admitted lease or None on refusal."""
        ...
