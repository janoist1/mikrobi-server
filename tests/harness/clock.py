"""One virtual-time pump per exchange, using CPython 3.12's ready queue."""

import asyncio
from collections.abc import Awaitable, Callable
from heapq import heappop, heappush
from typing import Any


def _poll(loop: Any, idle: asyncio.Future[None]) -> None:
    """A poll from another independent run must not keep this run awake."""
    if idle.done():
        return
    if any(h._callback is not _poll and not h.cancelled() for h in loop._ready):
        loop.call_soon(_poll, loop, idle)
    else:
        idle.set_result(None)


async def settle() -> None:
    loop = asyncio.get_running_loop()
    idle: asyncio.Future[None] = loop.create_future()
    loop.call_soon(_poll, loop, idle)
    await idle


class Clock:
    """Only the pump advances. Always drain runnable work before the next deadline."""

    def __init__(self) -> None:
        self.now = 0
        self._order = 0
        self._driver = asyncio.Lock()
        self._waiting: list[tuple[int, int, asyncio.Future[None]]] = []

    @property
    def pending(self) -> int:
        return sum(not waiter.done() for _, _, waiter in self._waiting)

    async def delay(self, us: int) -> None:
        if type(us) is not int or us < 0:
            raise ValueError("invalid virtual delay")
        waiter = asyncio.get_running_loop().create_future()
        self._order += 1
        heappush(self._waiting, (self.now + us, self._order, waiter))
        await waiter

    async def advance(self, us: int) -> None:
        """Unit-test pump with a fixed horizon."""
        if type(us) is not int or us < 0:
            raise ValueError("invalid virtual step")
        target = self.now + us
        await self.pump(lambda: False, target)

    async def pump(
        self,
        finished: Callable[[], bool],
        target: int | None = None,
        io: Callable[[], Awaitable[object] | None] | None = None,
    ) -> None:
        if self._driver.locked():
            raise RuntimeError("concurrent clock drivers")
        async with self._driver:
            while True:
                await settle()
                if finished():
                    return
                if io and (waiting := io()) is not None:
                    await waiting
                    continue
                while self._waiting and self._waiting[0][2].done():
                    heappop(self._waiting)
                if target is not None and (not self._waiting or self._waiting[0][0] > target):
                    self.now = target
                    return
                if not self._waiting:
                    raise AssertionError("no runnable work or virtual deadline")
                self.now, _, waiter = heappop(self._waiting)
                waiter.set_result(None)
