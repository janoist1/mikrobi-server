"""One service-owned lookup for the configured origin, independent of turn cancellation."""

from asyncio import Event, TaskGroup, timeout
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
    Concurrent waiters share one bounded service job. A native lookup may
    outlive the coroutine, so timeout permanently consumes its sole slot.
    """

    def __init__(self, group: TaskGroup) -> None:
        super().__init__()
        self._group = group
        self._pending: _Lookup | None = None

    async def resolve(self, host: str, port: int = 0, family: Any = 0) -> list[ResolveResult]:
        if self._pending is None:
            self._pending = _Lookup()
            self._group.create_task(self._lookup(host, port, family, self._pending))
        job = self._pending
        await job.ready.wait()
        if not job.result:
            raise OSError("gateway lookup failed")
        return job.result.copy()

    async def _lookup(self, host: str, port: int, family: Any, job: _Lookup) -> None:
        try:
            async with timeout(5):
                job.result = await super().resolve(host, port, family)
        except TimeoutError:
            return
        except Exception:
            pass
        finally:
            job.ready.set()
        self._pending = None
