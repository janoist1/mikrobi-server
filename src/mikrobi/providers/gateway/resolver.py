"""One service-owned lookup for the configured origin, independent of turn cancellation."""

from asyncio import Event, Task, TaskGroup
from typing import Any

from aiohttp import ThreadedResolver
from aiohttp.abc import ResolveResult

ADDONS = "172.30.33."
"""Where the Supervisor puts the containers of add-ons, 172.30.33.0/24. A bridge inside
the host, so it is neither the home network nor the address of the host itself."""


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
    Only addresses that begin with `within` count. The connection goes to exactly
    the checked address, so a later answer of the name server changes nothing.
    """

    def __init__(self, group: TaskGroup, *, within: str = "") -> None:
        super().__init__()
        self._group = group
        self._within = within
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

    def _near(self, address: str) -> bool:
        return address.startswith(self._within)

    async def _lookup(self, host: str, port: int, family: Any, job: _Lookup) -> None:
        try:
            found = await super().resolve(host, port, family)
            job.result = [one for one in found if self._near(one["host"])]
        except Exception:
            pass
        finally:
            self._pending = None
            job.ready.set()
