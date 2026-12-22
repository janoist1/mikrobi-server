"""Fixed reservations on the session loop, with exit-driven capacity recovery."""

from asyncio import CancelledError, Event, Task, current_task, get_running_loop
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from mikrobi.identity.principals import DemoPrincipal
from mikrobi.metrics.trace import Trace
from mikrobi.runtime_workers.link import Link, LinkedWork
from mikrobi.runtime_workers.process import Child, complete, prewarm
from mikrobi.sessions.core.ports import Clock, Effect, Fence, wait_until
from mikrobi.sessions.core.session import (
    JOIN_MARGIN_US,
    Reclamation,
    Session,
    WorkerError,
    WorkerFailed,
    WorkerTimeout,
)
from mikrobi.sessions.core.writer import ABORT_US, PASS_US, WAKE_MARGIN_US

TERM_GRACE_US = 5_000
# A retired job has no work deadline left and must not cost the successor its
# turn early. One late wake and the pass that fences are all the turn needs.
RETIRED_MARGIN_US = WAKE_MARGIN_US + PASS_US


class Workers:
    """Pre: one owner loop, one lifetime. Post: shutdown joins every reservation.

    Idle, assigned and warming interpreters together never exceed child_slots.
    A failed warm loses capacity rather than retrying in an unbounded loop.
    One contained effect per pool: blocking, or linked with a data stream. The
    warm hook of its module runs in each child before that child can be leased.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        short_slots: int = 2,
        blocking: Effect | None = None,
        linked: LinkedWork | None = None,
        warm: Callable[[], object] | None = None,
        child_slots: int = 1,
    ) -> None:
        if (blocking and linked) or (warm and not (blocking or linked)):
            raise ValueError("expected one contained worker")
        for cap in (short_slots, child_slots):
            if type(cap) is not int or not 1 <= cap <= 32:
                raise ValueError("invalid worker cap")
        self.clock = clock
        self._short_slots = short_slots
        self._child_slots = child_slots
        self._blocking = blocking
        # Nothing else may queue ahead of a short job.
        self._threads = ThreadPoolExecutor(short_slots)
        self._linked = linked
        self._warm = warm
        self._idle: list[Child] = []
        self._warming: set[Task[None]] = set()
        self._active: set[Lease] = set()
        self._opened = self._closed = False

    async def __aenter__(self) -> "Workers":
        if self._opened:
            raise RuntimeError("pool already used")
        self._opened = True
        if self._blocking or self._linked:
            try:
                for _ in range(self._child_slots):
                    self._idle.append(await self._prewarm())
            except BaseException:
                await self._close()
                raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._close()

    async def _close(self) -> None:
        self._closed = True
        await complete(self._drain())

    async def _drain(self) -> None:
        leases = tuple(self._active)
        for lease in leases:
            lease.cancel(lease._clock.now + ABORT_US)
        for lease in leases:
            await lease._released.wait()
        for task in tuple(self._warming):
            await task
        for child in self._idle:
            child.kill()
        for child in self._idle:
            await child.wait()
        self._idle.clear()
        self._threads.shutdown(wait=False)  # Every reservation has drained.

    async def _prewarm(self) -> Child:
        if self._linked:
            return await prewarm(self._linked, self._warm, linked=True)
        assert self._blocking is not None
        if self._warm:
            return await prewarm(self._blocking, self._warm)
        return await prewarm(self._blocking)

    async def _replace(self, reclamation: Reclamation, unused: Child | None) -> None:
        if unused is not None:
            await unused.wait()
        if self._closed:
            return
        try:
            self._idle.append(await self._prewarm())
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

    def bind_linked(self, session: Session, clock: Clock | None = None) -> "LinkedAdmission":
        """`clock` is the one of the session, if it has another origin than the pool's."""
        return LinkedAdmission(self, session, (), clock)

    def _reserve(self, lease: "Lease", short: tuple[Effect, ...]) -> bool:
        if not self._opened or self._closed:
            return False
        registered = self._linked if isinstance(lease, LinkedLease) else self._blocking
        if registered is not None and lease._work is registered:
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
        unused = None if lease._started else lease._child
        if unused is not None and unused.link is not None and lease._offered:
            # The holder may have written to the link before dispatch. No later
            # turn may inherit those bytes, so this child cannot be leased again.
            unused.kill()
        elif unused is not None:
            self._idle.append(unused)
        if lease._child is None or lease._child in self._idle:
            self._restored(lease._reclamation)
        elif unused is not None or not self._closed:
            task = get_running_loop().create_task(self._replace(lease._reclamation, unused))
            self._warming.add(task)
            task.add_done_callback(self._warming.discard)
        lease._released.set()


class _Capability:
    """One session capability. Identity checks precede both reservation and dispatch."""

    def __init__(
        self,
        pool: Workers,
        owner: Session,
        short: tuple[Effect, ...],
        clock: Clock | None = None,
    ) -> None:
        self._pool = pool
        self._clock = pool.clock if clock is None else clock
        self._owner = owner
        self._short = short

    def _acquire[L: Lease](
        self, kind: type[L], fence: Fence, deadline_us: int, work: Callable[..., None]
    ) -> L | None:
        session = self._owner
        if (
            isinstance(session._admission.principal, DemoPrincipal)
            or not session.live(fence)
            or type(deadline_us) is not int
            or deadline_us - JOIN_MARGIN_US <= self._clock.now
        ):
            return None
        lease = kind(self._pool, self._clock, session, fence, deadline_us, work)
        if not self._pool._reserve(lease, self._short):
            session.trace.increment("drops")
            return None
        if not session.spawn(fence, lease._run):
            lease._withdraw()
            return None
        lease._offered = True
        if lease._child is not None and lease._child.link is not None:
            lease._child.link.bind(lambda: session.live(fence))
        session._workers[lease] = (fence, lease._retire)
        lease._trace.queue(self._pool._sample(lease._trace), 0)
        # Session.spawn may skip the body on retirement or cancellation before
        # first entry. Its first step is already ahead of us on the ready queue.
        get_running_loop().call_soon(lease._withdraw)
        return lease


class Admission(_Capability):
    def try_acquire(self, fence: Fence, deadline_us: int, work: Effect) -> "Lease | None":
        return self._acquire(Lease, fence, deadline_us, work)


class LinkedAdmission(_Capability):
    def try_acquire(self, fence: Fence, deadline_us: int, work: LinkedWork) -> "LinkedLease | None":
        return self._acquire(LinkedLease, fence, deadline_us, work)


class Lease:
    """Pre: reserved on the session loop. Only post and thread entry cross it.

    A successful wait includes delivery of accepted callbacks. Cancellation
    and thread entry compete under one lock. If cancellation wins, the stub
    cannot start work and only the pool waits for the executor to drain.
    Expiry fails the caller, but only verified local stop releases the session
    barrier. Capacity belongs to the pool until the actual exit callback.
    """

    def __init__(
        self,
        pool: Workers,
        clock: Clock,
        session: Session,
        fence: Fence,
        deadline: int,
        work: Callable[..., None],
    ) -> None:
        self._pool = pool
        self._clock = clock
        self._session = session
        self._fence = fence
        self._trace = session.trace
        self._reclamation = session._reclamation
        self._deadline = deadline
        self._cutoff = deadline - JOIN_MARGIN_US
        self._queued = self._clock.now
        self._work = work
        self._child: Child | None = None
        self._offered = self._started = self._entered = self._exited = False
        self._failed = self._sealed = False
        self._error: type[WorkerError] | None = None
        self._pending = 0
        self._lock = Lock()
        self._result = Event()
        self._stopped = Event()
        self._released = Event()
        # Waiting tasks and the cancel requests that a failure already answers for.
        self._joiners: dict[Task[object], int] = {}
        self._limit: int | None = None
        self._act = self._cutoff  # When the limit of a cancel or retirement acts.
        self._alarm_at = self._cutoff
        self._sleeps_to: int | None = None  # What the alarm's running timer was set to.
        self._alarm: Task[None] | None = None
        self._kill_timer: Task[None] | None = None
        # The fence of the turn sent the kill, not the caller's own cancel before it.
        self.killed_by_fence = False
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
            self._sealed = True
            self._pending = 0
        # The work deadline no longer applies. A limit its owner sets does, in either order.
        limit = self._clock.now + ABORT_US
        self._deadline, self._cutoff = limit + 1, limit - RETIRED_MARGIN_US
        if self._limit is not None:
            self._bound_wait()
        self._end_by(limit, RETIRED_MARGIN_US)

    def _withdraw(self) -> None:
        if not self._started and not self._exited:
            self._finish()

    async def join(self) -> None:
        """Raise WorkerTimeout or WorkerFailed, although their fence also cancels the joiner.

        That one request is delivered as the failure. Any other cancellation of
        the joiner, before or after it, stays a CancelledError. Once the lease
        was cancelled or retired, only its exit matters and not its outcome.
        """
        task = current_task()
        assert task is not None
        self._joiners[task] = task.cancelling()
        try:
            await self._result.wait()
        except CancelledError:
            if self._error is None or task.cancelling() != self._joiners[task]:
                raise
        finally:
            del self._joiners[task]
        if self._error is not None:
            raise self._error

    async def _run(self, fence: Fence) -> None:
        if self._sealed:
            self._withdraw()
            return
        if self._clock.now >= self._cutoff:
            self._fail(WorkerTimeout)
            self._withdraw()
            return
        self._started = True
        loop = get_running_loop()
        self._arm()
        if self._child is not None:
            self._observer = loop.create_task(self._reap(self._child))
            try:
                self._child.start()
            except Exception:
                self._fail(WorkerFailed)
        else:
            self._submit_short()
        # The session owns this stop barrier independently of the caller's wait.
        while not self._stopped.is_set():
            try:
                await self._stopped.wait()
            except CancelledError:
                if self._limit is None:
                    self.cancel(self._clock.now + ABORT_US)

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
            completion = loop.run_in_executor(self._pool._threads, invoke)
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
            self._fail(WorkerFailed)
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
            failed = self._failed and self._limit is None
            if self._limit is None:
                missed = self._started and not self._child and not self._entered and not failed
                late = self._started and (missed or now >= self._deadline)
                if self._pending and not late and not failed:
                    return
            else:
                late = now > self._limit or now >= self._deadline
            # Remove the exited lease before a synchronous failure fence.
            self._stop()
            if failed:
                self._fail(WorkerFailed)
            elif late:
                self._fail(WorkerTimeout)
        self._pool._release(self)

    def _stop(self) -> None:
        self._session._workers.pop(self, None)
        if self._alarm:
            self._alarm.cancel()
        self._stopped.set()
        self._result.set()

    async def _expire(self) -> None:
        while self._clock.now < self._alarm_at:
            self._sleeps_to = self._alarm_at
            await wait_until(self._clock, self._sleeps_to)
        self._fail(WorkerTimeout)

    def _fail(self, error: type[WorkerError]) -> None:
        """End the wait and fence the turn, once and in one step.

        A started job holds its turn open, so the latest turn is its own. That
        includes a job of a retired stream whose exit cannot be verified.
        """
        if self._error is not None:
            return
        self._error = error
        self._unlink()
        # After an abort the session alone judges and counts the overrun.
        if error is WorkerTimeout and self._session.local_deadline_us is None:
            self._trace.increment("timeouts")
        self._result.set()
        # The fence cancels in this same step. Charge only its own request.
        waiting = [task for task, seen in self._joiners.items() if task.cancelling() == seen]
        self._session._fail(self._session._latest)
        for task in waiting:
            self._joiners[task] = task.cancelling()

    def _unlink(self) -> None:
        if self._child is not None and self._child.link is not None:
            self._child.link.close()

    def cancel(self, deadline_us: int) -> None:
        self._end_by(deadline_us, JOIN_MARGIN_US)

    def _end_by(self, deadline_us: int, margin_us: int) -> None:
        # Every fence, retirement and expiry of live work comes through here.
        self._unlink()
        if self._stopped.is_set():
            return
        limit = min(deadline_us, self._clock.now + ABORT_US)
        act = limit - margin_us
        if self._limit is not None:
            tighter = deadline_us < self._limit
            if tighter:
                self._limit = deadline_us
            if act < self._act:
                self._act = act
                self._bound_wait()
            if (
                self._kill_timer
                and self._child
                and (tighter or self._session.local_deadline_us is not None)
            ):
                self._kill_timer.cancel()
                self._kill_timer = None
                self._kill(self._child)
            return
        with self._lock:
            self._sealed = True
        self._limit, self._act = limit, act
        if not self._started:
            return  # The queued session child still owns its dispatch credit.
        if self._exited:
            self._settle()
        elif self._child is None and not self._entered:
            self._stop()
        else:
            self._cancel_running()

    def _bound_wait(self) -> None:
        # An alarm that already wakes, or gets a later time, reads that time itself.
        # A new one would cost it a pass.
        waking = self._sleeps_to is not None and self._sleeps_to <= self._clock.now
        sooner = min(self._act, self._cutoff) < self._alarm_at
        self._alarm_at = min(self._act, self._cutoff)
        if sooner and not waking and self._alarm and self._error is None:
            self._alarm.cancel()
            self._arm()

    def _arm(self) -> None:
        self._sleeps_to = None
        self._alarm = get_running_loop().create_task(self._expire())

    def _cancel_running(self) -> None:
        self._bound_wait()
        if self._child is not None:
            self._child.terminate()
            if self._session.local_deadline_us is not None:
                self._kill(self._child)
            else:
                # An alarm due within the grace fences the turn, which kills at once.
                self._kill_timer = get_running_loop().create_task(self._kill_later(self._child))

    async def _kill_later(self, child: Child) -> None:
        await wait_until(self._clock, self._clock.now + TERM_GRACE_US)
        self._kill_timer = None
        self._kill(child)

    def _kill(self, child: Child) -> None:
        self.killed_by_fence = self._session.local_deadline_us is not None
        child.kill()


class LinkedLease(Lease):
    """A lease of a child with a data stream. The stream ends with the lease's cancellation."""

    @property
    def link(self) -> Link:
        """Usable from admission on. After a normal exit it still returns the child's last bytes."""
        assert self._child is not None and self._child.link is not None
        return self._child.link
