"""One injected timeline and one ordered connection per synthetic exchange."""

from typing import Protocol


class Scheduler(Protocol):
    """Only the driver advances time. Workers may only read it or wait.

    Pre: nonnegative integer microseconds on the owning asyncio loop.
    Post: advance wakes due waits in (deadline, registration) order, including
    waits registered by directly resumed workers, and ends at the target.
    Inv: time never goes backwards. Cancelled waits never fire.
    """

    @property
    def now(self) -> int: ...
    async def delay(self, us: int) -> None: ...
    async def advance(self, us: int) -> None: ...


type Frame = str | bytes


class Port(Protocol):
    """Single writer and reader. Each send commits one whole v1 message.

    Pre: open for sending. Post: close ends input to the peer after the
    committed prefix. A receive at end raises EOFError. Inv: FIFO, no retries.
    """

    async def send(self, frame: Frame) -> None: ...
    async def receive(self) -> Frame: ...
    async def close(self) -> None: ...


class Recognizer(Protocol):
    async def recognize(self, samples: int) -> int: ...


class Model(Protocol):
    async def reply(self, recognition: int) -> int: ...


class Synthesizer(Protocol):
    async def synthesize(self, segment: int) -> bytes: ...


class Effects(Protocol):
    """Only the live owner may dispatch to its synthetic scope, once per operation.

    Post: ambiguous failure can mean committed. Inv: no blind re-dispatch.
    """

    def apply(self, scope: int, operation: int) -> None: ...
