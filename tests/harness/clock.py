"""Cooperative virtual time. Never replace a process or event-loop clock."""

import asyncio
from heapq import heappop, heappush


class Clock:
    """Implements Scheduler. Workers await delay directly and use no real timers."""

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
        if type(us) is not int or us < 0:
            raise ValueError("invalid virtual step")
        if self._driver.locked():
            raise RuntimeError("concurrent clock drivers")
        async with self._driver:
            await self._advance_to(self.now + us)

    async def _advance_to(self, target: int) -> None:
        await self._checkpoint()
        while self._waiting and self._waiting[0][0] <= target:
            deadline, _, waiter = heappop(self._waiting)
            if not waiter.done():
                self.now = deadline
                waiter.set_result(None)
                await self._checkpoint()
        self.now = target

    @staticmethod
    async def _checkpoint() -> None:
        """Run tasks already ready, including the worker just released."""
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        loop.call_soon(ready.set)
        await ready.wait()

    async def run_until(self, task: asyncio.Task[object], deadline: int) -> None:
        """Run one provider chain to completion or stop at its absolute deadline."""
        await self.advance(0)
        while not task.done() and self.now < deadline:
            next_due = self._waiting[0][0] if self._waiting else deadline
            await self.advance(min(deadline, next_due) - self.now)
