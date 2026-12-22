"""One service-owned lookup for the configured origin, independent of turn cancellation."""

from asyncio import Event, Task, TaskGroup
from typing import Any

from aiohttp import ThreadedResolver
from aiohttp.abc import ResolveResult


class _Lookup:
    def __init__(self) -> None:
        self.ready = Event()
        self.result: list[ResolveResult] = []


class Resolver(ThreadedResolver):
    """Pre: a single origin and address family. Post: no turn owns a DNS task.

    Connector caching is off so aiohttp cannot start shielded per-turn tasks.
    Concurrent waiters share one service job. A native lookup cannot be
    interrupted, so the job holds the sole slot exactly until it returns. Each
    waiter is bounded by its own connect limit and never frees the slot.
    """

    def __init__(self, group: TaskGroup) -> None:
        super().__init__()
        self._group = group
        self._pending: _Lookup | None = None
        self._task: Task[None] | None = None

    async def resolve(self, host: str, port: int = 0, family: Any = 0) -> list[ResolveResult]:
        if self._pending is None:
            self._pending = _Lookup()
            self._task = self._group.create_task(self._lookup(host, port, family, self._pending))
        job = self._pending
        await job.ready.wait()
        if not job.result:
            raise OSError("gateway lookup failed")
        return job.result.copy()

    def stop(self) -> None:
        """Service exit only. Stop waiting, although the native thread may still run."""
        if self._task is not None:
            self._task.cancel()

    async def _lookup(self, host: str, port: int, family: Any, job: _Lookup) -> None:
        try:
            job.result = await super().resolve(host, port, family)
        except Exception:
            pass
        finally:
            self._pending = None
            job.ready.set()
