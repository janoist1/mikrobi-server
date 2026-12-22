"""One service-owned lookup for the single speech host, independent of turn cancellation."""

from asyncio import Event, Task, TaskGroup
from typing import Any

from aiohttp import ThreadedResolver
from aiohttp.abc import ResolveResult


class Resolver(ThreadedResolver):
    """Pre: one host and address family. Post: no turn owns a lookup or its thread.

    A native lookup cannot be cancelled. All waiters therefore share one job.
    Until it returns no second one starts, however many turns give up on it.
    """

    def __init__(self, jobs: TaskGroup) -> None:
        super().__init__()
        self._jobs = jobs
        self._job: Task[None] | None = None

    async def resolve(self, host: str, port: int = 0, family: Any = 0) -> list[ResolveResult]:
        if self._job is None:
            self._ready = Event()
            self._result: list[ResolveResult] = []
            self._job = self._jobs.create_task(self._lookup(host, port, family))
        # A later job may replace these while this waiter is still queued.
        ready, result = self._ready, self._result
        await ready.wait()
        if not result:
            raise OSError("lookup failed")
        return result.copy()

    async def _lookup(self, host: str, port: int, family: Any) -> None:
        try:
            self._result.extend(await super().resolve(host, port, family))
        except Exception:
            pass  # The empty result reports it without the host name.
        finally:
            self._job = None
            self._ready.set()

    def cancel(self) -> None:
        if self._job is not None:
            self._job.cancel()
