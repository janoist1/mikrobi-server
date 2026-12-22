"""A blocking provider call that ignores cancellation, inside the terminable SV-052 child."""

from asyncio import CancelledError, get_running_loop

from mikrobi.sessions.core.ports import Effect, Fence, WorkerAdmission, WorkerLease
from mikrobi.sessions.core.session import CancelHook, Session, WorkerError

# The pool kills a cancelled child this long after its first signal. A test holds the
# value equal to the one of the pool, which this package may not import.
KILL_GRACE_US = 5_000


class ContainmentError(Exception):
    """No child was started for this call. The turn stays usable if it was live."""


async def contained(
    session: Session,
    workers: WorkerAdmission,
    fence: Fence,
    provider: str,
    deadline_us: int,
    work: Effect,
) -> None:
    """Pre: turn work of this live fence. `work` is the registered blocking effect of an
    SV-052 pool, which starts the child in the loop pass after the admission.

    Post: returns once the child has done the work and exited. Expiry fences the
    turn and raises the pool's WorkerTimeout. The fence kills the child and the
    turn joins its exit, so no result and no thread can outlive it. If only the
    caller is cancelled, it stops the child and leaves after the verified exit.

    An abort marks a cancel dispatch only for a child that was started and whose exit
    the pool has not seen. If there is nothing to cancel, the marker is null, and an
    abort before the provider class was taken leaves none. An exit that the pool has
    still to observe counts as running, because the pool sends its kill then too.
    A cancelled caller has its child killed after the grace of the pool. An abort from
    then on sends no cancel of its own, so its marker is null as well.
    """
    loop = get_running_loop()
    call = _Call(session, fence, provider, deadline_us)
    # The pool queues the start of the child during the admission. The class is taken
    # right before it and the start noted right behind it, all in one pass.
    reserving = loop.call_soon(call.reserve)
    call.lease = workers.try_acquire(fence, deadline_us, work)
    if call.lease is None:
        reserving.cancel()
        raise ContainmentError("worker refused")
    loop.call_soon(call.start_passed)
    try:
        await call.lease.join()
    except CancelledError:
        await call.stop(call.lease)
        raise
    finally:
        if call.hook is not None:
            call.hook.release()
    if call.hook is None:
        raise ContainmentError("provider unavailable")


class _Call:
    """Inv: a child starts only while its call holds the provider class, and the call
    keeps it until the exit was seen. So one class never has two children."""

    def __init__(self, session: Session, fence: Fence, provider: str, deadline_us: int) -> None:
        self._session, self._fence, self._provider = session, fence, provider
        self._deadline_us = deadline_us
        self._started = self._fenced = False
        self._kill_due_us: int | None = None
        self.lease: WorkerLease | None = None
        self.hook: CancelHook | None = None

    def reserve(self) -> None:
        assert self.lease is not None
        self.hook = self._session.on_cancel(self._fence, self._provider, self._killed)
        if self.hook is None:
            # The class is taken or the turn is over. The pool withdraws a lease that is
            # cancelled before its start.
            self.lease.cancel(self._deadline_us)

    def start_passed(self) -> None:
        # The pool itself fences the turn if it cannot start the child, before this runs.
        self._started = True

    def _killed(self, _: int) -> None:
        # The fence cancels the workers of the turn before it runs any hook, so nothing is
        # left to do. The session drops a worker in the step that sees its exit.
        self._fenced = True
        now, due = self._session._clock.now, self._kill_due_us
        killed = due is not None and now >= due
        if killed or not self._started or self.lease not in self._session._workers:
            raise RuntimeError("nothing to cancel")

    async def stop(self, lease: WorkerLease) -> None:
        """Hold on to the child until it has exited or the turn has taken it over."""
        self._kill_due_us = self._session._clock.now + KILL_GRACE_US
        lease.cancel(self._deadline_us)
        while not self._fenced:
            try:
                await lease.join()
            except CancelledError:
                continue
            except WorkerError:
                pass  # The pool has fenced the turn, which joins the child.
            return
