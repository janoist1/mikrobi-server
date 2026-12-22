"""Fixed reservations on the session loop, with exit-driven capacity recovery."""

from asyncio import CancelledError, Event, Task, get_running_loop
from threading import Lock

from mikrobi.identity.principals import DemoPrincipal
from mikrobi.metrics.trace import Trace
from mikrobi.runtime_workers.process import Child, prewarm
from mikrobi.sessions.core.ports import Clock, Effect, Fence, wait_until
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.core.writer import ABORT_US

# Leave room for 20 ms of wake lag, exit notification and session join passes.
KILL_MARGIN_US = 70_000
TERM_GRACE_US = 5_000


class Workers:
    """Pre: one owner loop, one lifetime. Post: shutdown joins every reservation.

    Idle, assigned and warming interpreters together never exceed child_slots.
    A failed warm loses capacity rather than retrying in an unbounded loop.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        short_slots: int = 2,
        blocking: Effect | None = None,
        child_slots: int = 1,
    ) -> None:
        for cap in (short_slots, child_slots):
            if type(cap) is not int or not 1 <= cap <= 32:
                raise ValueError("invalid worker cap")
        self.clock = clock
        self._short_slots = short_slots
        self._child_slots = child_slots
        self._blocking = blocking
        self._idle: list[Child] = []
        self._warming: set[Task[None]] = set()
        self._active: set[Lease] = set()
        self._opened = self._closed = False

    async def __aenter__(self) -> "Workers":
        if self._opened:
            raise RuntimeError("pool already used")
        self._opened = True
        if self._blocking is not None:
            try:
                for _ in range(self._child_slots):
                    self._idle.append(await prewarm(self._blocking))
            except BaseException:
                await self._close()
                raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._close()

    async def _close(self) -> None:
        self._closed = True
        # A cancelled owner must not cancel the sole waiter on a child.
        finished = Event()
        draining = get_running_loop().create_task(self._drain())
        draining.add_done_callback(lambda _: finished.set())
        interrupted = False
        while not finished.is_set():
            try:
                await finished.wait()
            except CancelledError:
                interrupted = True
        draining.result()
        if interrupted:
            raise CancelledError

    async def _drain(self) -> None:
        leases = tuple(self._active)
        for lease in leases:
            lease.cancel(self.clock.now + ABORT_US)
        for lease in leases:
            await lease.join()
        for task in tuple(self._warming):
            await task
        for child in self._idle:
            child.kill()
        for child in self._idle:
            await child.wait()
        self._idle.clear()

    async def _replace(self) -> None:
        assert self._blocking is not None
        try:
            self._idle.append(await prewarm(self._blocking))
        except Exception:
            # Stay degraded until the next pool lifetime.
            return

    @property
    def usage(self) -> tuple[int, int]:
        """Reserved short and contained slots, including dispatch and cancellation."""
        contained = sum(job._child is not None for job in self._active)
        return len(self._active) - contained, contained

    def bind(self, session: Session, *, short: tuple[Effect, ...] = ()) -> "Admission":
        return Admission(self, session, short)

    def _reserve(self, lease: "Lease", short: tuple[Effect, ...]) -> bool:
        if not self._opened or self._closed:
            return False
        if lease._work is self._blocking:
            if not self._idle:
                return False
            lease._child = self._idle.pop()
        elif self.usage[0] >= self._short_slots or not any(lease._work is job for job in short):
            return False
        self._active.add(lease)
        return True

    def _sample(self, trace: Trace) -> int:
        count = sum(job._trace is trace for job in self._active)
        trace.sample("active_workers", count)
        return count

    def _release(self, lease: "Lease") -> None:
        self._active.remove(lease)
        if lease._child is not None:
            if not lease._started:
                self._idle.append(lease._child)
            elif not self._closed:
                task = get_running_loop().create_task(self._replace())
                self._warming.add(task)
                task.add_done_callback(self._warming.discard)
        if not self._sample(lease._trace) and lease._trace.markers.get("server_abort_received"):
            lease._trace.mark("server_workers_reclaimed")


class Admission:
    """One session capability. Identity checks precede both reservation and dispatch."""

    def __init__(self, pool: Workers, owner: Session, short: tuple[Effect, ...]) -> None:
        self._pool = pool
        self._owner = owner
        self._short = short

    def try_acquire(self, fence: Fence, deadline_us: int, work: Effect) -> "Lease | None":
        session = self._owner
        if (
            isinstance(session._admission.principal, DemoPrincipal)
            or not session.live(fence)
            or type(deadline_us) is not int
            or deadline_us <= self._pool.clock.now
        ):
            return None
        lease = Lease(self._pool, session, fence, deadline_us, work)
        if not self._pool._reserve(lease, self._short):
            session.trace.increment("drops")
            return None
        if not session.spawn(fence, lease._run):
            lease._withdraw()
            return None
        lease._trace.queue(self._pool._sample(lease._trace), 0)
        # Session.spawn may skip the body on retirement or cancellation before
        # first entry. Its first step is already ahead of us on the ready queue.
        get_running_loop().call_soon(lease._withdraw)
        return lease


class Lease:
    """Reserved -> started -> exited, or withdrawn before first dispatch.

    Cancellation is orthogonal: it closes the callback gate immediately,
    but a started reservation belongs to its worker until observed exit.
    Only post and the short worker entry cross the loop boundary.
    """

    def __init__(
        self, pool: Workers, session: Session, fence: Fence, deadline: int, work: Effect
    ) -> None:
        self._pool = pool
        self._clock = pool.clock
        self._session = session
        self._fence = fence
        self._trace = session.trace
        self._deadline = deadline
        self._queued = self._clock.now
        self._work = work
        self._child: Child | None = None
        self._started = self._failed = self._sealed = False
        self._lock = Lock()
        self._done = Event()
        self._limit: int | None = None
        self._timer: Task[None] | None = None
        self._observer: Task[None] | None = None

    def post(self, effect: Effect) -> bool:
        """Use the bounded ingress before a loop wake and recheck at delivery."""
        if not self._allowed():
            self._fence.discarded()
            return False

        def deliver() -> None:
            if self._allowed():
                effect()
            else:
                self._fence.discarded()

        return self._session.post(self._fence, deliver)

    def _allowed(self) -> bool:
        with self._lock:
            return self._started and not self._sealed and self._clock.now < self._deadline

    def _withdraw(self) -> None:
        if not self._started and not self._done.is_set():
            self._finish()

    async def join(self) -> None:
        await self._done.wait()

    async def _run(self, fence: Fence) -> None:
        if self._sealed:
            self._withdraw()
            return
        if self._clock.now >= self._deadline:
            self._trace.increment("timeouts")
            self._withdraw()
            raise TimeoutError
        self._started = True
        loop = get_running_loop()
        self._timer = loop.create_task(self._expire())
        if self._child is not None:
            self._observer = loop.create_task(self._reap(self._child))
            try:
                self._child.start()
            except Exception:
                self._failed = True
                self.cancel(self._clock.now)
        else:
            self._submit_short()
        while not self._done.is_set():
            try:
                await self.join()
            except CancelledError:
                # The session may interrupt cleanup repeatedly. Keep its join
                # open through actual exit, even if the cutoff already fired.
                limit = self._session.local_deadline_us
                self.cancel(limit if limit is not None else self._clock.now + ABORT_US)
        if self._failed:
            raise RuntimeError("worker failed")

    def _submit_short(self) -> None:
        loop = get_running_loop()

        def invoke() -> None:
            try:
                if self._allowed():
                    loop.call_soon_threadsafe(self._trace.queue, 1, self._clock.now - self._queued)
                    self._work()
            except BaseException:
                # Never transfer an exception or its arguments out of the thread.
                self._failed = True

        try:
            completion = loop.run_in_executor(None, invoke)
        except RuntimeError:
            self._failed = True
            self._finish()
        else:
            # No joiner receives this future: cancelling it can hide a live thread.
            completion.add_done_callback(lambda _: self._finish())

    async def _reap(self, child: Child) -> None:
        if await child.entered():
            self._trace.queue(1, self._clock.now - self._queued)
        elif self._limit is None:
            self._failed = True
            self.cancel(self._clock.now)
        status = await child.wait()
        if status and self._limit is None:
            self._failed = True
        self._finish()

    def _finish(self) -> None:
        with self._lock:
            self._sealed = True
        if self._timer:
            self._timer.cancel()
        now = self._clock.now
        if self._limit is not None and now > self._limit:
            self._trace.increment("timeouts")
        elif self._started and self._limit is None and now >= self._deadline:
            self._failed = True
            self._trace.increment("timeouts")
        self._pool._release(self)
        self._done.set()

    async def _expire(self) -> None:
        await wait_until(self._clock, self._deadline)
        self._trace.increment("timeouts")
        self._failed = True
        self.cancel(self._deadline + ABORT_US)

    def cancel(self, deadline_us: int) -> None:
        if self._done.is_set():
            return
        if self._limit is not None:
            # A crossed local abort may shorten an existing cleanup budget.
            if deadline_us < self._limit:
                self._limit = deadline_us
                if self._child and self._timer:
                    self._timer.cancel()
                    self._timer = None
                    self._child.kill()
            return
        with self._lock:
            self._sealed = True
        self._limit = min(deadline_us, self._clock.now + ABORT_US)
        if self._trace.markers.get("server_abort_received"):
            self._trace.expect(("server_workers_reclaimed",))
        if not self._started:
            # The queued session child still consumes its dispatch credit.
            return
        assert self._timer is not None
        self._timer.cancel()
        if self._child is not None:
            self._child.terminate()
            kill_at = min(self._limit - KILL_MARGIN_US, self._clock.now + TERM_GRACE_US)
            if self._clock.now >= kill_at:
                self._timer = None
                self._child.kill()
            else:
                self._timer = get_running_loop().create_task(self._kill_at(self._child, kill_at))

    async def _kill_at(self, child: Child, deadline: int) -> None:
        await wait_until(self._clock, deadline)
        self._timer = None
        child.kill()
