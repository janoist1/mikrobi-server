"""In-process providers exchange only synthetic numeric aliases and vector bytes."""

import asyncio
from enum import Enum, auto

from tests.harness.contracts import Scheduler


class Fault(Enum):
    OK = auto()
    FAIL = auto()
    STALL = auto()
    LATE = auto()


class ProviderError(Exception):
    pass


class Provider:
    """One script per provider. LATE ignores cancellation until its original deadline."""

    def __init__(self, clock: Scheduler, latency: int, fault: Fault = Fault.OK, audio: bytes = b""):
        self.clock, self.latency, self.fault = clock, latency, fault
        self.audio = audio
        self.active = 0

    async def _work(self) -> None:
        until = self.clock.now + self.latency
        self.active += 1
        try:
            if self.fault == Fault.STALL:
                await asyncio.Event().wait()
            try:
                await self.clock.delay(self.latency)
            except asyncio.CancelledError:
                if self.fault != Fault.LATE:
                    raise
                await self.clock.delay(until - self.clock.now)
            if self.fault == Fault.FAIL:
                raise ProviderError
        finally:
            self.active -= 1

    async def recognize(self, samples: int) -> int:
        assert samples > 0
        await self._work()
        return 1

    async def reply(self, recognition: int) -> int:
        await self._work()
        return recognition

    async def synthesize(self, segment: int) -> bytes:
        assert segment > 0 and self.audio
        await self._work()
        return self.audio


class Ambiguous(Exception):
    pass


class Journal:
    """HA or storage double. ambiguous chooses pre/post-commit loss of acknowledgement."""

    def __init__(self, scope: int, *, ambiguous: bool | None = None):
        self.scope, self.ambiguous = scope, ambiguous
        self.attempts: list[int] = []
        self.committed: list[int] = []

    def apply(self, scope: int, operation: int) -> None:
        if scope <= 0 or scope != self.scope:
            raise PermissionError
        if operation not in self.attempts:
            self.attempts.append(operation)
            if self.ambiguous is not False:
                self.committed.append(operation)
        if self.ambiguous is not None:
            raise Ambiguous
