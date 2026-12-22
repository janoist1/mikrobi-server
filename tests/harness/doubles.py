"""In-process providers exchange only synthetic numeric aliases and vector bytes."""

import asyncio
from enum import Enum, auto

from tests.harness.contracts import Scheduler
from tests.harness.trace import Trace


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
        self.trace: Trace | None = None

    async def _work(self, stage: str) -> None:
        trace = self.trace
        if trace and "server_abort_received" in trace.server:
            trace.rejected_provider = True
            raise AssertionError("FEN-6: provider started after fence")
        if trace and stage == "model":
            trace.mark("server_reply_dispatched")
        if trace and stage == "tts":
            trace.mark("server_synthesis_requested")
        try:
            await self._wait(stage, trace)
        except ProviderError:
            if trace:
                trace.mark("server_workers_reclaimed")
            raise
        if not trace:
            return
        if "server_abort_received" in trace.server:
            trace.late += 1
        elif stage == "asr":
            trace.mark("server_asr_final")
        elif stage == "model":
            trace.mark("server_first_model_text", "server_first_speakable_segment")
        else:
            trace.mark("server_first_opus")

    async def _wait(self, stage: str, trace: Trace | None) -> None:
        until = self.clock.now + self.latency
        self.active += 1
        try:
            if self.fault == Fault.STALL:
                await asyncio.Event().wait()
            await self.clock.delay(self.latency)
            if self.fault == Fault.FAIL:
                raise ProviderError
        except asyncio.CancelledError:
            if trace:
                trace.first("server_abort_received")
                trace.first("server_abort_output_dropped")
                if trace.loss:
                    trace.first("server_abort_turn_fenced")
                trace.mark(f"server_{stage}_cancel_dispatched", "server_cancel_dispatch_complete")
                worker = asyncio.current_task()
                assert worker
                worker.add_done_callback(lambda _: trace.mark("server_abort_local_work_stopped"))
            try:
                if self.fault != Fault.LATE:
                    raise
                await self.clock.delay(until - self.clock.now)
            finally:
                if trace:
                    trace.mark(f"server_{stage}_cancel_completed", "server_workers_reclaimed")
        finally:
            self.active -= 1

    async def recognize(self, samples: int) -> int:
        assert samples > 0
        await self._work("asr")
        return 1

    async def reply(self, recognition: int) -> int:
        await self._work("model")
        return recognition

    async def synthesize(self, segment: int) -> bytes:
        assert segment > 0 and self.audio
        await self._work("tts")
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
        self.attempts.append(operation)
        if self.ambiguous is not False:
            self.committed.append(operation)
        if self.ambiguous is not None:
            raise Ambiguous
