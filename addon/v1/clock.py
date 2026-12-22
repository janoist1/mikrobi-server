"""The process clock, and the view of it that one connection gets."""

from asyncio import sleep
from time import monotonic_ns

from mikrobi.sessions.core.ports import Clock


class Monotonic:
    """Whole microseconds. It never restarts while the process lives."""

    @property
    def now(self) -> int:
        return monotonic_ns() // 1_000

    async def delay(self, us: int) -> None:
        await sleep(us / 1_000_000)


class Since:
    """The same clock with its own origin, because a trace of metrics-v1.0 ends after 7 days."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._origin = clock.now

    @property
    def now(self) -> int:
        return self._clock.now - self._origin

    async def delay(self, us: int) -> None:
        await self._clock.delay(us)
