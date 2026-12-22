"""The supported scheduling envelope on a real asyncio loop, in virtual or in wall time.

Every timer fires up to 20 ms late and every ready pass costs 10 ms, together.
The loop, its timer heap and its pass order are asyncio's own in both modes. In
virtual time a pass and an idle wait move a counter, so the numbers are exact.
In wall time the same loop spins and sleeps on the monotonic clock.
"""

import asyncio
import selectors
import socket
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from math import ceil
from threading import Event, get_ident
from time import monotonic_ns
from typing import Any

LATE_US = 20_000
PASS_US = 10_000


@dataclass(eq=False)
class Job:
    """One native call in the default executor. `host` is set for a name lookup, `owner`
    is the task that asked for the call and `asker` the object whose method it runs."""

    host: str | None
    owner: asyncio.Task[Any] | None
    asker: object = None
    done: Event = field(default_factory=Event)
    thread: int | None = None


class _Selector(selectors.DefaultSelector):
    loop: "Loop"

    def select(self, timeout: float | None = None) -> Any:
        return self.loop.wait(super().select, timeout)


class Loop(asyncio.SelectorEventLoop):
    """Inv: time is read only through `us`. No timer fires before its deadline."""

    def __init__(self, *, wall: bool, late_us: int = LATE_US, pass_us: int = PASS_US) -> None:
        self._us = 0
        self._origin = monotonic_ns()
        self.wall, self._late, self._pass = wall, late_us, pass_us
        self._began = 0
        self.max_late = self.max_pass = 0
        self.jobs: list[Job] = []
        self.native = asyncio.Event()
        selector = _Selector()
        selector.loop = self
        super().__init__(selector)
        # A timer may come up to one pass early, so that the next pass is not too late for it.
        if 0 < pass_us <= late_us:
            self._clock_resolution = (pass_us - 1) / 1e6

    @property
    def inside(self) -> bool:
        """The measured load, injected or not, stayed inside the envelope."""
        return self.max_late <= LATE_US and self.max_pass <= PASS_US

    @property
    def us(self) -> int:
        return (monotonic_ns() - self._origin) // 1000 if self.wall else self._us

    def time(self) -> float:
        return self.us / 1e6

    def burn(self, us: int) -> None:
        """Keep the loop busy."""
        if not self.wall:
            self._us += us
            return
        end = self.us + us
        while self.us < end:
            pass

    def wait(self, select: Callable[[float | None], Any], timeout: float | None) -> Any:
        # The loop has chosen this wait already, so the rest of the pass counts towards it.
        until = None if timeout is None else self.us + ceil(round(timeout * 1e6, 3))
        self.burn(max(0, self._pass - (self.us - self._began)))
        self.max_pass = max(self.max_pass, self.us - self._began)
        if until is None:
            events = select(None)
        elif self.wall:
            events = select(max(0, until - self.us) / 1e6)
        else:
            events = select(0)
            if not events:
                self._us = max(self._us, until)
        self._began = self.us
        return events

    def call_at(  # type: ignore[override]
        self, when: float, callback: Any, *args: Any, context: Any = None
    ) -> Any:
        def fire() -> None:
            self.max_late = max(self.max_late, self.us - round(when * 1e6))
            callback(*args)

        return super().call_at(when + self._late / 1e6, fire, context=context)

    def arrive(self, us: int, callback: Callable[[], None]) -> None:
        """An outside event such as a process exit, seen by the next pass and never early."""
        super().call_at((self.us + us + self._pass) / 1e6, callback)

    async def shutdown_default_executor(self, *args: Any, **kwargs: Any) -> None:
        """Join real threads in real time. A virtual timeout would pass at once."""
        await super().shutdown_default_executor(None)

    def run_in_executor(  # type: ignore[override]
        self, executor: Any, func: Any, *args: Any
    ) -> Any:
        """Remember native jobs, which survive the cancellation of their waiter."""
        host = args[0] if func is socket.getaddrinfo else None
        # A hook can run outside every task.
        owner = asyncio.current_task(self) if self.is_running() else None
        frame = getattr(owner and owner.get_coro(), "cr_frame", None)
        job = Job(host, owner, frame.f_locals.get("self") if frame else None)

        def call() -> Any:
            job.thread = get_ident()
            try:
                return func(*args)
            finally:
                job.done.set()

        self.jobs.append(job)
        self.native.set()
        return super().run_in_executor(executor, call)


class Clock:
    """The session's clock port on that loop."""

    def __init__(self, loop: Loop) -> None:
        self._loop = loop

    @property
    def now(self) -> int:
        return self._loop.us

    async def delay(self, us: int) -> None:
        await asyncio.sleep(us / 1e6)


def run[T](
    scenario: Callable[[Loop], Coroutine[Any, Any, T]],
    *,
    wall: bool = False,
    late_us: int = LATE_US,
    pass_us: int = PASS_US,
) -> tuple[T, Loop]:
    loops: list[Loop] = []

    def factory() -> Loop:
        loops.append(Loop(wall=wall, late_us=late_us, pass_us=pass_us))
        return loops[0]

    with asyncio.Runner(loop_factory=factory) as runner:

        async def main() -> T:
            return await scenario(loops[0])

        return runner.run(main()), loops[0]
