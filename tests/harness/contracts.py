"""One injected timeline and one ordered connection per synthetic exchange."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


class Scheduler(Protocol):
    """Only the harness pump advances time. Workers may only read it or wait.

    Pre: nonnegative integer microseconds on the owning asyncio loop.
    Post: advance wakes due waits in (deadline, registration) order, including
    waits registered through task or queue hops, and ends at the target.
    Inv: time never goes backwards. Cancelled waits never fire.
    """

    @property
    def now(self) -> int: ...
    async def delay(self, us: int) -> None: ...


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


@dataclass(frozen=True)
class Services:
    """Only these adapters and a numeric stage sink cross the server boundary."""

    scope: int
    asr: Recognizer
    model: Model
    tts: Synthesizer
    storage: Effects
    ha: Effects
    report: Callable[[int, str, int], None]


class ServerSide(Protocol):
    """Pre: upgraded sim connection. Post: closed port and all work joined.

    Inv: one writer, no concurrent sends or receives. On cancellation fence
    before ack, never publish late results. Serve until loss or goodbye.
    Use the injected clock and ports only. No executors, real timers or
    server-owned sockets. Join all turn tasks, including nested work, before
    reporting server_abort_local_work_stopped at clock.now + 1 on each abort.
    Until the next listen_open or EOF, only existing session tasks and
    new readers of the port may run, without other waits. No turn work may restart.
    The harness cannot observe work done inline in the session task.
    """

    async def serve(self, port: Port, services: Services, clock: Scheduler) -> None: ...
