"""Fixed reservations on the session loop, with exit-driven capacity recovery."""

from asyncio import CancelledError, Event, Task, current_task, get_running_loop
from threading import Lock

from mikrobi.identity.principals import DemoPrincipal
from mikrobi.metrics.trace import Trace
from mikrobi.runtime_workers.process import Child, prewarm
from mikrobi.sessions.core.ports import Clock, Effect, Fence, wait_until
from mikrobi.sessions.core.session import PASS_US, Reclamation, Session, WorkerTimeout
from mikrobi.sessions.core.writer import ABORT_US, WAKE_MARGIN_US

# Every wait ends inside its limit even if the alarm wakes late, its dispatch
# takes one pass and resuming the joiner another. 100 ms limits fire at 60 ms.
WORK_MARGIN_US = WAKE_MARGIN_US + 2 * PASS_US
# Three notification passes, worker and lease. At a turn fence three more
# passes belong to the session join, leaving no grace for another timer.
KILL_MARGIN_US = WAKE_MARGIN_US + 5 * PASS_US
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
            await lease._released.wait()
        for task in tuple(self._warming):
            await task
        for child in self._idle:
            child.kill()
        for child in self._idle:
            await child.wait()
        self._idle.clear()

    async def _replace(self, reclamation: Reclamation) -> None:
        assert self._blocking is not None
        try:
            self._idle.append(await prewarm(self._blocking))
        except Exception:
            return  # A lost slot is never given back.
        self._restored(reclamation)

    def _restored(self, reclamation: Reclamation) -> None:
        # A closing pool admits nothing again, so its slots stay outstanding.
        if not self._closed:
            reclamation.give_back()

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
        lease._reclamation.borrow()
        return True

    def _sample(self, trace: Trace) -> int:
        count = sum(job._trace is trace for job in self._active)
        trace.sample("active_workers", count)
        return count

    def _release(self, lease: "Lease") -> None:
        self._active.remove(lease)
        self._sample(lease._trace)
        if lease._child is None or not lease._started:
            if lease._child is not None:
                self._idle.append(lease._child)
            self._restored(lease._reclamation)
        elif not self._closed:
            task = get_running_loop().create_task(self._replace(lease._reclamation))
            self._warming.add(task)
            task.add_done_callback(self._warming.discard)
        lease._released.set()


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
        session._workers[lease] = (fence, lease._retire)
        lease._trace.queue(self._pool._sample(lease._trace), 0)
        # Session.spawn may skip the body on retirement or cancellation before
        # first entry. Its first step is already ahead of us on the ready queue.
        get_running_loop().call_soon(lease._withdraw)
        return lease


class Lease:
    """Pre: reserved on the session loop. Only post and thread entry cross it.

    A successful wait includes delivery of accepted callbacks. Cancellation
    and thread entry compete under one lock. If cancellation wins, the stub
    cannot start work and only the pool waits for the executor to drain.
    Expiry fails the caller, but only verified local stop releases the session
    barrier. Capacity belongs to the pool until the actual exit callback.
    """

    def __init__(
        self, pool: Workers, session: Session, fence: Fence, deadline: int, work: Effect
    ) -> None:
        self._pool = pool
        self._clock = pool.clock
        self._session = session
        self._fence = fence
        self._trace = session.trace
        self._reclamation = session._reclamation
        self._deadline = deadline
        self._cutoff = deadline - WORK_MARGIN_US
        self._queued = self._clock.now
        self._work = work
        self._child: Child | None = None
        self._started = self._entered = self._exited = False
        self._failed = self._sealed = self._expired = False
        self._retired = False
        self._pending = 0
        self._lock = Lock()
        self._result = Event()
        self._stopped = Event()
        self._released = Event()
        # Waiting tasks and the cancel requests that expiry already answers for.
        self._joiners: dict[Task[object], int] = {}
        self._limit: int | None = None
        self._alarm: Task[None] | None = None
        self._kill_timer: Task[None] | None = None
        self._observer: Task[None] | None = None

    def post(self, effect: Effect) -> bool:
        """Reserve delivery before the mailbox can wake the loop."""
        with self._lock:
            if not self._started or self._sealed or self._clock.now >= self._deadline:
                self._fence.discarded()
                return False
            if not self._session.post(self._fence, lambda: self._deliver(effect)):
                return False
            self._pending += 1
            return True

    def _deliver(self, effect: Effect) -> None:
        with self._lock:
            self._pending -= 1
        try:
            if self._limit is None and not self._failed and self._clock.now < self._deadline:
                effect()
            else:
                self._fence.discarded()
        finally:
            self._settle()

    def _retire(self) -> None:
        # Session.retire purges the mailbox in this same loop step. Compete
        # with thread entry under its lock before the stream can be replaced.
        with self._lock:
            self._sealed = self._retired = True
            self._pending = 0
        self.cancel(self._clock.now + ABORT_US)

    def _withdraw(self) -> None:
        if not self._started and not self._exited:
            self._finish()

    async def join(self) -> None:
        """Expiry raises WorkerTimeout, although its fence also cancels the joiner.

        That one request is delivered as the timeout. Any other cancellation of
        the joiner, before or after expiry, stays a CancelledError.
        """
        task = current_task()
        assert task is not None
        self._joiners[task] = task.cancelling()
        try:
            await self._result.wait()
        except CancelledError:
            if not self._expired or task.cancelling() != self._joiners[task]:
                raise
        finally:
            del self._joiners[task]
        if self._expired:
            raise WorkerTimeout

    async def _run(self, fence: Fence) -> None:
        if self._sealed:
            self._withdraw()
            return
        if self._clock.now >= self._cutoff:
            self._timeout()
            self._withdraw()
            return
        self._started = True
        loop = get_running_loop()
        self._alarm = loop.create_task(self._expire(self._cutoff))
        if self._child is not None:
            self._observer = loop.create_task(self._reap(self._child))
            try:
                self._child.start()
            except Exception:
                self._failed = True
                self.cancel(self._clock.now)
        else:
            self._submit_short()
        # The session owns this stop barrier independently of the caller's wait.
        while not self._stopped.is_set():
            try:
                await self._stopped.wait()
            except CancelledError:
                if self._limit is None:
                    self.cancel(self._clock.now + ABORT_US)
        if self._failed:
            self._session._fail(fence)

    def _submit_short(self) -> None:
        loop = get_running_loop()

        def invoke() -> None:
            with self._lock:
                if self._sealed or self._clock.now >= self._cutoff:
                    return
                self._entered = True
            try:
                loop.call_soon_threadsafe(self._trace.queue, 1, self._clock.now - self._queued)
                self._work()
            except BaseException:
                # Never transfer an exception or its arguments out of the thread.
                self._failed = True
            finally:
                with self._lock:
                    self._sealed = True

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
        self._exited = True
        if self._kill_timer:
            self._kill_timer.cancel()
        self._settle()

    def _settle(self) -> None:
        if not self._exited or self._released.is_set():
            return
        if not self._stopped.is_set():
            now = self._clock.now
            if self._limit is None:
                missed = (
                    self._started and not self._child and not self._entered and not self._failed
                )
                late = self._started and (missed or now >= self._deadline)
                if self._pending and not late and not self._failed:
                    return
            else:
                late = now > self._limit or now >= self._deadline
            # Remove the exited lease before a synchronous timeout fence.
            self._stop()
            if late and not self._expired:
                self._timeout()
        self._pool._release(self)

    def _stop(self) -> None:
        self._session._workers.pop(self, None)
        if self._alarm:
            self._alarm.cancel()
        self._stopped.set()
        self._result.set()

    async def _expire(self, at: int) -> None:
        await wait_until(self._clock, at)
        self._timeout()

    def _timeout(self) -> None:
        self._trace.increment("timeouts")
        self._expired = True
        self._result.set()
        if self._retired:
            return
        # The fence cancels in this same step. Charge only its own request.
        waiting = [task for task, seen in self._joiners.items() if task.cancelling() == seen]
        self._session._fail(self._fence)
        for task in waiting:
            self._joiners[task] = task.cancelling()

    def cancel(self, deadline_us: int) -> None:
        if self._stopped.is_set():
            return
        if self._limit is not None:
            tighter = deadline_us < self._limit
            if tighter:
                self._limit = deadline_us
                self._bound_wait()
            if (
                self._kill_timer
                and self._child
                and (tighter or self._session.local_deadline_us is not None)
            ):
                self._kill_timer.cancel()
                self._kill_timer = None
                self._child.kill()
            return
        with self._lock:
            self._sealed = True
        self._limit = min(deadline_us, self._clock.now + ABORT_US)
        if not self._started:
            return  # The queued session child still owns its dispatch credit.
        if self._exited:
            self._settle()
        elif self._child is None and not self._entered:
            self._stop()
        else:
            self._cancel_running()

    def _bound_wait(self) -> None:
        assert self._limit is not None
        if self._alarm and not self._expired:
            self._alarm.cancel()
            at = min(self._limit - WORK_MARGIN_US, self._cutoff)
            self._alarm = get_running_loop().create_task(self._expire(at))

    def _cancel_running(self) -> None:
        assert self._limit is not None
        self._bound_wait()
        if self._child is not None:
            self._child.terminate()
            kill_at = min(self._limit - KILL_MARGIN_US, self._clock.now + TERM_GRACE_US)
            if self._session.local_deadline_us is not None or self._clock.now >= kill_at:
                self._child.kill()
            else:
                self._kill_timer = get_running_loop().create_task(
                    self._kill_at(self._child, kill_at)
                )

    async def _kill_at(self, child: Child, deadline: int) -> None:
        await wait_until(self._clock, deadline)
        self._kill_timer = None
        child.kill()
