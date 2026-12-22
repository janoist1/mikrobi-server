"""Single-loop ownership of one admitted socket and its latest turn."""

from asyncio import CancelledError, Event, Task, TaskGroup, sleep
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mikrobi.identity.admission import Admission
from mikrobi.metrics.trace import ABORT, PROVIDERS, SPEECH, Trace
from mikrobi.sessions.core.mailbox import Mailbox
from mikrobi.sessions.core.ports import (
    Child,
    Clock,
    Effect,
    Fence,
    Frame,
    Priority,
    Socket,
    TurnWork,
    WorkerLease,
    wait_until,
)
from mikrobi.sessions.core.stamps import LiveTrace
from mikrobi.sessions.core.writer import ABORT_US, CUTOFF_US, WAKE_MARGIN_US, Write, Writer
from mikrobi.sessions.core.writer import PASS_US as PASS_US

REMOTE_US = 1_000_000
# Member completion, group exit and the owner's done callback.
UNWIND_PASSES = 3
# The timer's own task, then one pass per cleanup await, then the unwind.
JOIN_PASSES = 1 + 2 + UNWIND_PASSES
# Preserve the tested 32-level immediate unwind, then rate-limit a child
# that keeps suppressing cancellation. The cutoff counts the timeout once.
INTERRUPT_BURST = 32
CLEANUP_CUTOFF_US = ABORT_US - WAKE_MARGIN_US - JOIN_PASSES * PASS_US
# Closing the socket takes two passes, as for a blocked write, so both share
# CUTOFF_US. A lease must wake its joiner too, so it acts two passes earlier, at
# 40 ms of 100. The deepest supported path is turn code around gather or a
# TaskGroup with a join inside. After one late wake it takes the pass of the
# timer's task, of the join, of the group's callback and of the turn code.
JOIN_MARGIN_US = ABORT_US - CUTOFF_US + 2 * PASS_US


class WorkerError(Exception):
    """Raised by a join after the lease fenced its own turn. No detail crosses over."""


class WorkerTimeout(WorkerError, TimeoutError):
    """The lease expired. The worker may still run and the pool still owns it."""


class WorkerFailed(WorkerError):
    """The work raised, or its process was lost."""


class Reclamation:
    """What one turn still holds, on the owner loop. Outlives its session slot.

    Post: after an abort that found borrowed slots, the last of the turn's own
    join and every slot return publishes the marker. Until then it stays null.
    Inv: only live turns borrow, so nothing is borrowed after the abort. A slot
    is returned once it can be admitted again, never when its replacement failed.
    """

    def __init__(self, trace: Trace) -> None:
        self._trace = trace
        self._slots = 0
        self._applicable = self._joined = False

    def borrow(self) -> None:
        self._slots += 1

    def give_back(self) -> None:
        self._slots -= 1
        self._publish()

    def abort(self) -> None:
        if self._slots:
            self._applicable = True
            self._trace.expect(("server_workers_reclaimed",))

    def join(self) -> None:
        self._joined = True
        self._publish()

    def _publish(self) -> None:
        if self._applicable and self._joined and not self._slots:
            self._trace.mark("server_workers_reclaimed")


@dataclass(slots=True, eq=False, repr=False)
class CancelHook:
    """Release on the owner loop. Only the dispatched registration may
    observe its own cancellation from another thread, once per stage.
    """

    _hooks: dict[str, "CancelHook"]
    _provider: str
    _fence: Fence
    _trace: Trace
    _dispatch: Callable[[int], None]
    _invoked: bool = False

    def release(self) -> bool:
        if self._hooks.get(self._provider) is not self:
            return False
        del self._hooks[self._provider]
        return True

    def _invoke(self, deadline: int) -> None:
        # Only this registration may submit provisional observations.
        self._invoked = True
        try:
            self._dispatch(deadline)
        except (Exception, CancelledError):
            self._trace.dispatch(self._provider, False)
        else:
            self._trace.dispatch(self._provider, True)

    def post_cancel(self, fence: Fence, step: str) -> bool:
        return (
            self._invoked and fence is self._fence and self._trace.post_cancel(self._provider, step)
        )


class Session:
    """Pre: committed admission and negotiated limits. Post: open exits fully joined.

    Inv: one epoch, one writer, at most one turn group. The fence cancels
    every member before yielding. Only the supervisor joins them.
    Work admitted while live can fail its owning turn even if it retires
    its stream before raising. The latest turn remains
    addressable for crossing controls after retirement but cannot authorize work.
    """

    def __init__(
        self,
        socket: Socket,
        clock: Clock,
        admission: Admission,
        is_current: Callable[[Admission], bool],
        frame_ms: int,
        max_payload: int,
    ) -> None:
        self._socket = socket
        self._clock = clock
        self._admission = admission
        self._is_current = is_current
        self._epoch = object()
        self.local_deadline_us: int | None = None
        self.socket_fence = Fence(self._epoch, 0)
        self._socket_trace = LiveTrace(clock, ())
        self._stopped = Event()
        self._stopped.set()
        self._opened = self._closed = self._reading = False
        self._active = self._finishing = self._answered = self._waiting = False
        self._latest: Fence | None = None
        self._stream: Fence | None = None
        self._task: Task[None] | None = None
        self._running: dict[Task[None], None] = {}
        # A lease registers through local completion. Notify it in the same
        # loop step when its callbacks are purged or the turn is fenced.
        self._workers: dict[WorkerLease, tuple[Fence, Effect]] = {}
        self._cutoff: Task[None] | None = None
        self._ack_timer: Task[None] | None = None
        self._controls: dict[Write, Task[None]] = {}
        self._dispatch: dict[str, CancelHook] = {}
        self._writer = Writer(
            socket, clock, frame_ms, max_payload, self.check, self.close, self._committed
        )

    @asynccontextmanager
    async def open(self) -> AsyncIterator[None]:
        if self._opened:
            raise RuntimeError("session already used")
        self._mail = Mailbox(self._clock, self._deliver)
        self._opened = True
        failure: Exception | CancelledError | None = None
        async with TaskGroup() as group:
            self._group = group
            self._pump = group.create_task(self._writer.run(group))
            try:
                self.check()
                yield
            except (Exception, CancelledError) as error:
                # Join cleanup before propagating reader loss or owner cancellation.
                failure = error
            finally:
                self.close()
                # Cancelling TaskGroup.__aexit__ would also cancel the cutoff.
                # Wait inside the group, deferring owner cancellation until join.
                while not self._stopped.is_set():
                    try:
                        await self._stopped.wait()
                    except CancelledError as error:
                        failure = error
        if failure is not None:
            raise failure

    def check(self) -> bool:
        if not self._opened or self._closed:
            return False
        if not self._is_current(self._admission):
            self.close(1008)
            return False
        return True

    def close(self, code: int = 1000) -> None:
        """End once. No admission check can reactivate an ended socket."""
        if self._closed or not self._opened:
            return
        if not self._is_current(self._admission):
            code = 1008
        self._closed = True
        if self._active:
            self._fence()
        self._writer.clear()
        for timer in self._controls.values():
            timer.cancel()
        self._controls.clear()
        if self._ack_timer:
            self._ack_timer.cancel()
        self._socket.abort(code)
        self._pump.cancel()

    async def receive(self) -> Frame:
        if self._reading:
            raise RuntimeError("reader already active")
        if not self.check():
            raise EOFError
        self._reading = True
        try:
            frame = await self._socket.receive()
        except (Exception, CancelledError):
            if self.check():
                self.close()
            raise
        finally:
            self._reading = False
        if not self.check():
            raise EOFError
        return frame

    @property
    def output_depth(self) -> int:
        return self._writer.depth

    @property
    def mailbox_depth(self) -> int:
        return self._mail.depth if self._opened else 0

    def _wire_settled(self) -> bool:
        return self.check() and not (self._active or self._waiting or self._controls)

    async def settled(self) -> bool:
        """Reject a premature wire opener immediately. Wait only for local cleanup."""
        if not self._wire_settled():
            return False
        stopped = self._stopped
        await stopped.wait()
        return self._wire_settled() and self._stopped is stopped

    def start(
        self,
        number: int,
        work: TurnWork,
        failure_cancel: str,
        *,
        applicable: Iterable[str] = SPEECH,
    ) -> Fence:
        """Open exactly the next turn. Refusal neither consumes IDs nor starts work."""
        # A committed terminal can be observed before the task's done callback.
        if self._task is not None and self._task.done():
            self._joined(self._task)
        expected = 1 if self._latest is None else self._latest.turn + 1
        if (
            not self._wire_settled()
            or self._task is not None
            or type(number) is not int
            or number != expected
            or number > 0xFFFFFFFF
        ):
            raise RuntimeError("turn unavailable")
        self.trace = LiveTrace(self._clock, applicable)
        self._reclamation = Reclamation(self.trace)
        self.local_deadline_us = None
        self._dispatch = {}
        self._latest = token = Fence(self._epoch, number, _trace=self.trace)
        self._stopped = Event()
        self._failure = failure_cancel
        self._active = True
        self._finishing = self._answered = self._overran = False
        self._children: TaskGroup | None = None
        self._mail.bind(self.trace, token)
        self._task = self._group.create_task(self._run(token, work))
        self._task.add_done_callback(self._joined)
        return token

    def live(self, fence: Fence) -> bool:
        return (
            self.check()
            and self._active
            and not self._finishing
            and (fence is self._latest or (self._stream is not None and fence is self._stream))
        )

    def stream(self, turn: Fence, number: int) -> Fence:
        if (
            turn is not self._latest
            or not self.live(turn)
            or self._stream is not None
            or type(number) is not int
            or not 1 <= number <= 0xFFFFFFFF
        ):
            raise RuntimeError("stream unavailable")
        self._stream = Fence(self._epoch, turn.turn, number, self.trace)
        self._mail.bind(self.trace, turn, self._stream)
        return self._stream

    def retire(self, stream: Fence) -> bool:
        if stream is not self._stream or not self.live(stream) or self._writer.pending(stream):
            return False
        # Seal queued executor entries before withdrawing their stream.
        for token, retire in tuple(self._workers.values()):
            if token is stream:
                retire()
        self.trace.finish_output()
        self._stream = None
        assert self._latest is not None
        self._mail.bind(self.trace, self._latest)
        return True

    def post(self, fence: Fence, effect: Effect, priority: Priority = Priority.NORMAL) -> bool:
        return self._opened and self._mail.offer(fence, effect, priority)

    def _deliver(self, fence: Fence, effect: Effect) -> None:
        if not self.live(fence):
            fence.discarded()
            return
        owner = self._latest
        try:
            effect()
        except (Exception, CancelledError):
            self._fail(owner)

    def mark(self, fence: Fence, name: str, *, sample: int | None = None) -> bool:
        if not self.live(fence):
            if fence.epoch is self._epoch:
                fence.discarded()
            return False
        self.trace.mark(name, sample=sample)
        return True

    def send(self, fence: Fence, frame: Frame, priority: Priority = Priority.NORMAL) -> bool:
        return self._enqueue(fence, frame, priority) is not None

    async def send_control(self, fence: Fence, frame: str) -> bool:
        """Wait for irrevocable commitment or withdrawal, independently of drain."""
        receipt = Event()
        item = self._enqueue(fence, frame, Priority.NORMAL, receipt)
        if item is None:
            return False
        await receipt.wait()
        # Replacement still closes the socket, but cannot undo a wire commit.
        self.check()
        return item.committed

    def _enqueue(
        self, fence: Fence, frame: Frame, priority: Priority, receipt: Event | None = None
    ) -> Write | None:
        if priority in (Priority.CANCEL, Priority.CLOSE):
            return None
        if fence is self.socket_fence:
            if not self.check() or not isinstance(frame, str) or priority == Priority.FILLER:
                return None
            trace = self._socket_trace
        elif self.live(fence):
            trace = self.trace
        else:
            if fence.epoch is self._epoch:
                fence.discarded(output=True)
            return None
        item = Write(fence, frame, priority, self._clock.now, trace, receipt=receipt)
        return item if self._writer.put(item) else None

    async def _run(self, token: Fence, work: TurnWork) -> None:
        end: str | None = None

        async def main(turn: Fence) -> None:
            nonlocal end
            end = await work(turn)

        # Turn work shares the children's cancellation budget and join.
        async with TaskGroup() as children:
            self._children = children
            if not self.spawn(token, main):
                return
        if self.live(token):
            assert end is not None
            self._finishing = True
            self._mail.bind(self.trace)
            terminal = Write(token, end, Priority.CLOSE, self._clock.now, self.trace)
            if not self._writer.put(terminal):
                self.close(1011)

    def spawn(self, fence: Fence, child: Child) -> bool:
        """Only live turn code can start children. Construct work inside the guard."""
        if not self.live(fence) or self._children is None:
            return False
        pending = self._child(fence, child)
        try:
            task = self._children.create_task(pending)
        except RuntimeError:
            # The last child can finish before the parent resumes from group exit.
            pending.close()
            return False
        self._running[task] = None
        task.add_done_callback(self._running.pop)
        return True

    async def _child(self, fence: Fence, child: Child) -> None:
        if self.live(fence):
            owner = self._latest
            try:
                await child(fence)
            except (Exception, CancelledError):
                self._fail(owner)

    def _fail(self, owner: Fence | None) -> None:
        if owner is not None and self.live(owner):
            self.cancel(owner, self._failure)

    def _joined(self, task: Task[None]) -> None:
        if task is not self._task:
            return
        if self._cutoff:
            self._cutoff.cancel()
            self._cutoff = None
        self._task = None
        self._children = None
        if self.trace.markers.get("server_abort_received") is not None:
            self.trace.mark("server_abort_local_work_stopped")
            if self.local_deadline_us is not None and self._clock.now > self.local_deadline_us:
                self._overrun()
        self._reclamation.join()
        self._stopped.set()

    def _overrun(self) -> None:
        """Local work outlived its abort. Count it once per turn, even on a closed socket."""
        if not self._overran:
            self._overran = True
            self.trace.increment("timeouts")
            self.close(1011)

    def on_cancel(
        self, fence: Fence, provider: str, dispatch: Callable[[int], None]
    ) -> CancelHook | None:
        if not self.live(fence) or provider not in PROVIDERS or provider in self._dispatch:
            return None
        hook = CancelHook(self._dispatch, provider, fence, self.trace, dispatch)
        self._dispatch[provider] = hook
        return hook

    def _retire(self) -> None:
        self._active = False
        self._stream = None
        self._mail.bind(self.trace)

    def _fence(self, announcement: Write | None = None) -> None:
        """Retire and purge before queuing the announcement ahead of reentrant hooks."""
        start = self._clock.now
        self.local_deadline_us = start + ABORT_US
        self.trace.expect(ABORT)
        self.trace.mark("server_abort_received")
        self._reclamation.abort()
        self._retire()
        self.trace.mark("server_abort_turn_fenced")
        available = self._writer.purge()
        self.trace.mark("server_abort_output_dropped")
        if not available:
            self.close(1011)
        elif announcement is not None:
            self._queue_control(announcement)
        contained = bool(self._workers)
        for worker in tuple(self._workers):
            worker.cancel(self.local_deadline_us)
        if self._task is None:
            self.trace.mark("server_abort_local_work_stopped")
        elif self._task.done():
            self._joined(self._task)
        else:
            self._cancel_members()
            self._cutoff = self._group.create_task(
                self._interrupt(self._task, self.local_deadline_us, contained)
            )
        pending = tuple(self._dispatch.values())
        self._dispatch.clear()
        for hook in pending:
            hook._invoke(start + REMOTE_US)

    def _cancel_members(self) -> None:
        # Cancel in spawn order, even if a member is already ready to resume.
        for member in tuple(self._running):
            member.cancel()

    async def _interrupt(self, task: Task[None], limit: int, contained: bool) -> None:
        """Force the unwind early and end the socket before the abort's one absolute limit.

        A worker's exit may take until the cutoff, plain turn work gets one pass
        after the interrupt. Once every exit was seen, only the counted join passes are left.
        """
        await wait_until(self._clock, limit - ABORT_US + CLEANUP_CUTOFF_US)
        cutoff = limit - ABORT_US + (CUTOFF_US if contained else CLEANUP_CUTOFF_US + PASS_US)
        # Each cancellation can enter another finally. Yield directly to
        # ready tasks without scheduling a new timer per nesting level.
        passes, spare = 0, UNWIND_PASSES if contained else 0
        while self._task is task and not task.done():
            now = self._clock.now
            if now >= cutoff:
                if self._workers or not spare or now + PASS_US > limit:
                    self._overrun()
                spare -= 1
            self._cancel_members()
            passes += 1
            if passes < INTERRUPT_BURST or (now >= cutoff and not self._overran):
                await sleep(0)
            else:
                # An out-of-contract child must not monopolize the loop.
                step = now + PASS_US
                await wait_until(self._clock, step if self._overran else min(step, cutoff))

    def cancel(self, fence: Fence, frame: str) -> bool:
        """Local detection. Allow the owner to interrupt a queued turn_end too."""
        if (
            not self.check()
            or not self._active
            or (fence is not self._latest and (self._stream is None or fence is not self._stream))
        ):
            return False
        self._waiting = True
        self._control(frame, True)
        return True

    def peer_cancel(self, turn: Fence, ack: str) -> bool:
        """Only the first peer cancel of the latest turn gets an acknowledgement."""
        if not self.check() or turn is not self._latest or self._answered:
            return False
        self._answered = True
        self._control(ack, False)
        return True

    def _control(self, frame: str, request: bool) -> None:
        assert self._latest is not None
        item = Write(self._latest, frame, Priority.CANCEL, self._clock.now, self.trace, request)
        if self._active:
            self._fence(item)
        else:
            self._queue_control(item)

    def _queue_control(self, item: Write) -> None:
        if not self.check():
            return
        if not self._writer.put(item):
            self.close(1011)
            return
        self._controls[item] = self._group.create_task(self._expire_control(item))

    async def _expire_control(self, item: Write) -> None:
        """Charge time waiting behind another frame's drain to this control."""
        await wait_until(self._clock, item.queued + CUTOFF_US)
        if self.check() and item in self._controls:
            self.trace.increment("timeouts")
            self.close(1011)

    def _committed(self, item: Write) -> None:
        if item.priority == Priority.CLOSE:
            self._retire()
            self._dispatch.clear()
        elif item.priority == Priority.CANCEL:
            self._controls.pop(item).cancel()
        if item.request:
            self._due = self._clock.now + REMOTE_US
            self._ack_timer = self._group.create_task(self._expire_ack(item.fence))

    async def _expire_ack(self, token: Fence) -> None:
        await wait_until(self._clock, self._due)
        if self.check() and self._latest is token and self._waiting:
            self.trace.increment("timeouts")
            self.close(1011)

    def acknowledge(self, turn: Fence) -> bool:
        if not self.check() or turn is not self._latest or self._ack_timer is None:
            return False
        if self._clock.now >= self._due:
            self.trace.increment("timeouts")
            self.close(1011)
            return False
        self._ack_timer.cancel()
        self._ack_timer = None
        self._waiting = False
        return True
