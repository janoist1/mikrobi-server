"""Single-loop ownership of one admitted socket and its latest turn."""

from asyncio import CancelledError, Event, Task, TaskGroup
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager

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
)
from mikrobi.sessions.core.writer import ABORT_US, Write, Writer

REMOTE_US = 1_000_000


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
        self._opened = self._closed = self._reading = False
        self._active = self._finishing = self._answered = self._waiting = False
        self._latest: Fence | None = None
        self._stream: Fence | None = None
        self._task: Task[None] | None = None
        self._running: dict[Task[None], None] = {}
        self._cutoff: Task[None] | None = None
        self._ack_timer: Task[None] | None = None
        self._controls: dict[Write, Task[None]] = {}
        self._dispatch: dict[str, Callable[[int], None]] = {}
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
                if self._task is not None:
                    stopped = Event()
                    self._task.add_done_callback(lambda _: stopped.set())
                    while not stopped.is_set():
                        try:
                            await stopped.wait()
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
            not self.check()
            or self._active
            or self._task is not None
            or self._waiting
            or self.output_depth
            or type(number) is not int
            or number != expected
            or number > 0xFFFFFFFF
        ):
            raise RuntimeError("turn unavailable")
        self.trace = Trace(self._clock, applicable)
        self._latest = token = Fence(self._epoch, number)
        self._failure = failure_cancel
        self._active = True
        self._finishing = self._answered = False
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
        self._stream = Fence(self._epoch, turn.turn, number)
        self._mail.bind(self.trace, turn, self._stream)
        return self._stream

    def retire(self, stream: Fence) -> bool:
        if stream is not self._stream or not self.live(stream) or self._writer.pending(stream):
            return False
        self._stream = None
        assert self._latest is not None
        self._mail.bind(self.trace, self._latest)
        return True

    def post(self, fence: Fence, effect: Effect, priority: Priority = Priority.NORMAL) -> bool:
        return self._opened and self._mail.offer(fence, effect, priority)

    def _deliver(self, fence: Fence, effect: Effect) -> None:
        if self.live(fence):
            owner = self._latest
            try:
                effect()
            except (Exception, CancelledError):
                self._fail(owner)

    def mark(self, fence: Fence, name: str, *, sample: int | None = None) -> bool:
        if not self.live(fence):
            return False
        self.trace.mark(name, sample=sample)
        return True

    def send(self, fence: Fence, frame: Frame, priority: Priority = Priority.NORMAL) -> bool:
        if not self.live(fence) or priority in (Priority.CANCEL, Priority.CLOSE):
            return False
        return self._writer.put(Write(fence, frame, priority, self._clock.now), self.trace)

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
            terminal = Write(token, end, Priority.CLOSE, self._clock.now)
            if not self._writer.put(terminal, self.trace):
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

    def on_cancel(self, fence: Fence, provider: str, dispatch: Callable[[int], None]) -> bool:
        if not self.live(fence) or provider not in PROVIDERS or provider in self._dispatch:
            return False
        self._dispatch[provider] = dispatch
        return True

    def _retire(self) -> None:
        self._active = False
        self._stream = None
        self._mail.bind(self.trace)

    def _fence(self, announcement: Write | None = None) -> None:
        """Retire and purge before queuing the announcement ahead of reentrant hooks."""
        start = self._clock.now
        self.trace.expect(ABORT)
        self.trace.mark("server_abort_received")
        self._retire()
        self.trace.mark("server_abort_turn_fenced")
        available = self._writer.purge()
        self.trace.mark("server_abort_output_dropped")
        if not available:
            self.close(1011)
        elif announcement is not None:
            self._queue_control(announcement)
        if self._task is None:
            self.trace.mark("server_abort_local_work_stopped")
        elif self._task.done():
            self._joined(self._task)
        else:
            self._cancel_members()
            self._cutoff = self._group.create_task(self._interrupt(self._task, start + ABORT_US))
        pending, self._dispatch = self._dispatch, {}
        for provider, dispatch in pending.items():
            try:
                dispatch(start + REMOTE_US)
            except (Exception, CancelledError):
                self.trace.dispatch(provider, False)
            else:
                self.trace.dispatch(provider, True)

    def _cancel_members(self) -> None:
        # Cancel in spawn order, even if a member is already ready to resume.
        for member in tuple(self._running):
            member.cancel()

    async def _interrupt(self, task: Task[None], deadline: int) -> None:
        """Interrupt cooperative cleanup that exhausted the original local budget."""
        await self._clock.delay(max(0, deadline - self._clock.now))
        if self._task is task and not task.done():
            self.trace.increment("timeouts")
            self.close(1011)
            # Each cancellation can enter another asynchronous finally.
            while not task.done():
                self._cancel_members()
                await self._clock.delay(0)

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
        item = Write(self._latest, frame, Priority.CANCEL, self._clock.now, request)
        if self._active:
            self._fence(item)
        else:
            self._queue_control(item)

    def _queue_control(self, item: Write) -> None:
        if not self.check():
            return
        if not self._writer.put(item, self.trace):
            self.close(1011)
            return
        self._controls[item] = self._group.create_task(self._expire_control(item))

    async def _expire_control(self, item: Write) -> None:
        """Charge time waiting behind another frame's drain to this control."""
        await self._clock.delay(max(0, item.queued + ABORT_US - self._clock.now))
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
        await self._clock.delay(max(0, self._due - self._clock.now))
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
