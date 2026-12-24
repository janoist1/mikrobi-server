"""The adapter as the server of SV-058's exchange, judged by the port evidence alone.

`backpressured` is not here. That scenario withdraws a media write which the transport
already holds, and then keeps talking on the same socket. SV-006 closes such a socket with
1011 (FEN-8), because half a message may be out. tests/sv_021/test_adapter.py covers it.
"""

import asyncio
from collections.abc import Callable

import pytest

from mikrobi.adapters.v1.turn.wire import TurnWire
from mikrobi.dialogue.turn.ports import Audio, Cancel, Next, Outcome, Role, Window
from mikrobi.sessions.core.ports import Clock, Effect, Fence, Frame
from tests.harness.contracts import Port, Scheduler, Services
from tests.harness.doubles import Ambiguous, Fault, ProviderError
from tests.harness.fixtures import SCENARIOS, Run
from tests.harness.scenario import exchange
from tests.sv_021.rig import FRAME, Room, Source, connected
from tests.sv_022.rig import CORE
from tests.sv_058.test_scenarios import CASES, OPEN

pytestmark = pytest.mark.asyncio
PROVIDERS_US = 50_000
STOPPED = "server_abort_local_work_stopped"


class Cable:
    """A harness port as the session's transport."""

    def __init__(self, port: Port) -> None:
        self.port = port
        self.closed: list[int] = []
        self.sent: list[Frame] = []

    async def receive(self) -> Frame:
        return await self.port.receive()

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        if not allowed():
            raise ConnectionError
        await self.port.send(frame)
        self.sent.append(frame)
        committed()

    def abort(self, code: int) -> None:
        self.closed.append(code)


class Reply:
    """One turn from the harness's providers through the adapter's wire."""

    def __init__(self, wire: TurnWire, services: Services, clock: Clock) -> None:
        self.wire, self.services, self.clock = wire, services, clock
        self.samples = 0
        self.closed = asyncio.Event()

    def hear(self, audio: Audio) -> None:
        self.samples += len(audio.pcm) // 2

    def stop(self, audio: Audio | None, windows: tuple[Window, ...]) -> None:
        self.closed.set()

    def drained(self) -> None:
        """No reply of these scenarios ends a conversation."""

    async def __call__(self, fence: Fence, /) -> str:
        await self.closed.wait()
        services, scope = self.services, self.services.scope
        try:
            await self._think(fence)
        except ProviderError:
            return self.wire.turn_end(Outcome.FAILED, Next.IDLE)
        self.wire.transcript("synthetic")
        self.wire.reply_begin(Role.ANSWER)
        source = Source()
        for chunk in (FRAME, None):
            source.chunks.put_nowait(chunk)
        assert await self.wire.play(Role.ANSWER, source, lambda _: None) == 480
        try:
            services.storage.apply(scope, fence.turn)
            services.ha.apply(scope, fence.turn)
        except Ambiguous:
            return self.wire.turn_end(Outcome.FAILED, Next.IDLE)
        return self.wire.turn_end(Outcome.OK, Next.IDLE)

    async def _think(self, fence: Fence) -> None:
        session, services = self.wire._session, self.services

        async def work() -> None:
            result = self.samples
            for provider in (services.asr.recognize, services.model.reply, services.tts.synthesize):
                output = await provider(result)
                if not session.live(fence):  # A late provider can outlive its cancellation.
                    raise asyncio.CancelledError
                result = output if isinstance(output, int) else 0

        thinking = asyncio.create_task(work())
        limit = asyncio.create_task(self.clock.delay(PROVIDERS_US))
        try:
            await asyncio.wait((thinking, limit), return_when=asyncio.FIRST_COMPLETED)
            if not thinking.done():
                assert session.cancel(fence, self.wire.cancel(Cancel.TIMEOUT))
            else:
                thinking.result()
        finally:
            for task in (thinking, limit):
                task.cancel()
            await asyncio.gather(thinking, limit, return_exceptions=True)


class Subject:
    async def serve(self, port: Port, services: Services, clock: Scheduler) -> None:
        class Talk:
            conversation = 0

            def listen(self, wire: TurnWire, *, manual: bool, called: int = 0) -> Reply:
                return Reply(wire, services, clock)

            def greet(self, wire: TurnWire) -> Reply:
                raise AssertionError("no wake in the harness")

        reported: set[int] = set()

        async def report(room: Room) -> None:
            """After the turn has joined and both cancels are settled, with no timer left."""
            state = room.adapter._state
            if state is None or state.wire.number in reported:
                return
            if room.session.trace.markers.get("server_abort_received") is None:
                return
            for _ in range(20):
                if await room.session.settled():
                    reported.add(state.wire.number)
                    services.report(state.wire.number, STOPPED, clock.now + 1)
                    return
                await asyncio.sleep(0)

        try:
            offer = await port.receive()
            async with connected(
                caps=tuple(CORE),
                talk=lambda *_: Talk(),
                transport=Cable(port),
                clock=clock,
                offer=offer,
            ) as room:
                while room.session.check():
                    try:
                        frame = await room.session.receive()
                    except EOFError:
                        break
                    await room.adapter.receive(frame)
                    await report(room)
            state = room.adapter._state
            if room.link.transport.closed and state and state.wire.number not in reported:
                if room.session.trace.markers.get(STOPPED) is not None:
                    services.report(state.wire.number, STOPPED, clock.now + 1)
        finally:
            await port.close()


@pytest.mark.parametrize("scenario", [name for name in SCENARIOS if name != "backpressured"])
async def test_scenario(scenario: str) -> None:
    suffix, _, _, outcome = CASES[scenario]
    run = Run(scenario, seed=7)
    await exchange(run, Subject())
    assert run.trace.wire == (OPEN + " " + suffix).split()
    assert run.trace.outcome == outcome
    delivered = scenario in ("normal", "ambiguous-ha")
    assert run.trace.played == (480 if delivered else 0)
    assert run.trace.shown == (2 if delivered else 0)


@pytest.mark.parametrize("stage", ["asr", "model", "tts"])
async def test_a_late_provider_is_fenced(stage: str) -> None:
    run = Run("normal", seed=4)
    provider = {"asr": run.asr, "model": run.model, "tts": run.tts}[stage]
    provider.latency, provider.fault = 60_000, Fault.LATE
    await exchange(run, Subject())
    assert run.trace.outcome == "expired" and run.trace.late == 1
    assert run.ha.attempts == run.storage.attempts == [2]
    assert not run.trace.shown and not run.trace.played


async def test_a_failed_provider_ends_the_turn() -> None:
    run = Run("normal", seed=2)
    run.model.fault = Fault.FAIL
    await exchange(run, Subject())
    assert run.trace.outcome == "failed" and not run.ha.attempts
