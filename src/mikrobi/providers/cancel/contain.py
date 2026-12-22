"""A blocking provider call that ignores cancellation, inside the terminable SV-052 child."""

from mikrobi.sessions.core.ports import Effect, Fence, WorkerAdmission
from mikrobi.sessions.core.session import Session


class ContainmentError(Exception):
    """Refused before the call started. The turn stays usable."""


async def contained(
    session: Session,
    workers: WorkerAdmission,
    fence: Fence,
    provider: str,
    deadline_us: int,
    work: Effect,
) -> None:
    """Pre: turn work of this live fence. `work` is the pool's registered blocking effect.

    Post: returns once the child has done the work and exited. Expiry fences the
    turn and raises the pool's WorkerTimeout. The fence kills the child and the
    turn joins its exit, so no result and no thread can outlive it.
    """
    # The fence kills the workers of the turn before it runs any hook, so the hook
    # has nothing left to do and only records that the kill has been sent.
    hook = session.on_cancel(fence, provider, lambda _: None)
    if hook is None:
        raise ContainmentError("provider unavailable")
    try:
        lease = workers.try_acquire(fence, deadline_us, work)
        if lease is None:
            raise ContainmentError("worker refused")
        await lease.join()
    finally:
        hook.release()
