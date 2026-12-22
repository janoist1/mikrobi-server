"""A blocking provider call that ignores cancellation, inside the terminable SV-052 child."""

from asyncio import CancelledError, get_running_loop

from mikrobi.sessions.core.ports import Effect, Fence, WorkerAdmission, WorkerLease
from mikrobi.sessions.core.session import CancelHook, Session, WorkerError


class ContainmentError(Exception):
    """The call did not run, and its child is gone. The turn stays usable."""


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
    A child that never started leaves no cancel marker. The call is over once its caller
    resumes, so an abort in the one pass between exit and resumption still marks it.
    """
    probe = session.on_cancel(fence, provider, lambda _: None)
    if probe is None:
        raise ContainmentError("provider unavailable")
    # Until the child starts there is no request that an abort could cancel.
    probe.release()
    lease = workers.try_acquire(fence, deadline_us, work)
    if lease is None:
        raise ContainmentError("worker refused")
    call = _Call(session, fence, provider, lease, deadline_us)
    # The pool has queued the start of the child already, so this runs right behind it.
    get_running_loop().call_soon(call.started)
    try:
        await lease.join()
    except CancelledError:
        await call.stop()
        raise
    finally:
        if call.hook is not None:
            call.hook.release()
    if call.hook is None:
        raise ContainmentError("provider unavailable")


class _Call:
    """Inv: a started child of a live turn has a hook until its exit was seen."""

    def __init__(
        self, session: Session, fence: Fence, provider: str, lease: WorkerLease, deadline_us: int
    ) -> None:
        self._session, self._fence, self._provider = session, fence, provider
        self._lease, self._deadline_us = lease, deadline_us
        self._fenced = False
        self.hook: CancelHook | None = None

    def started(self) -> None:
        # A turn that ended first has withdrawn the lease, and it refuses the hook.
        self.hook = self._session.on_cancel(self._fence, self._provider, self._killed)
        if self.hook is None:
            self._lease.cancel(self._deadline_us)

    def _killed(self, _: int) -> None:
        # The fence kills the workers of the turn before it runs any hook, so nothing is
        # left to do. The marker that follows records that the kill has been sent.
        self._fenced = True

    async def stop(self) -> None:
        """Hold on to the child until it has exited or the turn has taken it over."""
        self._lease.cancel(self._deadline_us)
        while not self._fenced:
            try:
                await self._lease.join()
            except CancelledError:
                continue
            except WorkerError:
                pass  # The pool has fenced the turn, which joins the child.
            return
