"""One virtual-time pump per exchange, using CPython 3.12's ready queue."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from heapq import heappop, heappush
from typing import Any


def _poll(loop: Any, idle: asyncio.Future[None]) -> None:
    """A poll from another independent run must not keep this run awake."""
    if idle.done():
        return
    ready = list(loop._ready)  # Garbage collection may schedule a callback while we look.
    if any(not hasattr(h, "_callback") for h in ready):
        idle.set_exception(RuntimeError("virtual clock needs asyncio Handle._callback"))
    elif (
        any(h._callback is not _poll and not h.cancelled() for h in ready)
        or list(loop._ready) != ready
    ):
        loop.call_soon(_poll, loop, idle)
    else:
        idle.set_result(None)


async def settle() -> None:
    loop = asyncio.get_running_loop()
    if not hasattr(loop, "_ready"):
        raise RuntimeError("virtual clock needs asyncio loop._ready")
    idle: asyncio.Future[None] = loop.create_future()
    handle = loop.call_soon(_poll, loop, idle)
    if not hasattr(handle, "_callback"):
        handle.cancel()
        raise RuntimeError("virtual clock needs asyncio Handle._callback")
    await idle


type OnCreate = Callable[[asyncio.Task[object]], None]


class _LoopGuard:
    """Loop hooks shared only while exchanges overlap. Other contexts pass through."""

    def __init__(self, loop: Any):
        self.original = loop.run_in_executor
        self.shadowed = "run_in_executor" in vars(loop)
        self.factory = loop.get_task_factory()
        self.active: ContextVar[OnCreate | None] = ContextVar("virtual exchange", default=None)
        self.users = 0

    def create(self, loop: Any, coro: Any, **kwargs: Any) -> Any:
        if self.factory is None:
            task = asyncio.Task(coro, loop=loop, **kwargs)
        else:
            task = self.factory(loop, coro, **kwargs)
        if observe := self.active.get():
            observe(task)
        return task

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.active.get():
            raise AssertionError("executor work is outside virtual time")
        return self.original(*args, **kwargs)


@contextmanager
def virtual_only(observe: OnCreate) -> Iterator[None]:
    loop: Any = asyncio.get_running_loop()
    guard = loop.run_in_executor
    if not isinstance(guard, _LoopGuard):
        guard = _LoopGuard(loop)
        loop.run_in_executor = guard
        loop.set_task_factory(guard.create)
    guard.users += 1
    token = guard.active.set(observe)
    try:
        yield
    finally:
        guard.active.reset(token)
        guard.users -= 1
        if not guard.users:
            loop.set_task_factory(guard.factory)
            if guard.shadowed:
                loop.run_in_executor = guard.original
            else:
                del loop.run_in_executor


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
