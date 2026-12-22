"""Run the attempts of one candidate through the real Endpointer, Session, Gateway and Trace.

The quota that enforces a live cap is the real ledger, set up by the service
double of tests/sv_005. tests/perf/reply/test_live.py guards that dependency.
"""

from asyncio import TaskGroup, create_task, sleep
from collections import deque
from collections.abc import AsyncIterator, Coroutine, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic_ns
from typing import Any, cast

from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.principals import Scope, SimPrincipal
from mikrobi.providers.gateway.client import Config, Gateway
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, ToolCall
from mikrobi.sessions.core.ports import Clock, Fence, wait_until
from mikrobi.sessions.core.session import Session
from tests.harness.clock import Clock as VirtualClock
from tests.sv_005.service import Service
from tools.bench.reply import parts
from tools.bench.reply.config import Attempt, Call, Candidate, Request, Requests
from tools.bench.reply.live import LiveRefused, Permit, open_model
from tools.bench.reply.speech import Upload, listen

HEARD = (
    "server_packet_received",
    "server_first_usable_pcm",
    "server_endpoint_decided",
    "server_asr_final",
)
SPOKEN = (
    "server_first_speakable_segment",
    "server_synthesis_requested",
    "server_first_synthesis_pcm",
    "server_first_opus",
    "server_socket_write",
)
MODEL = ("server_reply_dispatched", "server_first_model_text")


class WallClock:
    """Real time, for an approved live run only."""

    def __init__(self) -> None:
        self._origin = monotonic_ns()

    @property
    def now(self) -> int:
        return (monotonic_ns() - self._origin) // 1000

    async def delay(self, us: int) -> None:
        await sleep(us / 1e6)


@dataclass
class Budget:
    """Units left for the process. Each session gets the rest as its hard quota."""

    left: int
    # A live model attempt had no accepted usage. Nothing may be sent after it.
    stopped: bool = False


@dataclass(frozen=True, slots=True)
class Observed:
    """One finished attempt. path tells which report it belongs to. A live model attempt that
    had to open a connection is on the path cold, whatever it asked for."""

    attempt: Attempt
    path: str
    reply_class: str
    upload: Upload
    outcome: str
    correct: bool
    trace: dict[str, Any]
    partial_us: int | None
    stream_end_us: int | None
    proposal_us: int | None
    characters: int
    first_characters: int | None


def is_correct(request: Request, direct: bool, text: str, calls: Sequence[Call]) -> bool:
    """Judge what the robot would do. A stem check cannot judge style or facts."""
    if direct:
        return request.fast
    expected = [] if request.answer.call is None else [request.answer.call]
    said = text.casefold()
    return list(calls) == expected and all(stem in said for stem in request.must_include)


class Turn:
    """TurnWork for one attempt. Only its first segment is synthesized."""

    def __init__(
        self,
        attempt: Attempt,
        candidate: Candidate,
        requests: Requests,
        session: Session,
        scope: Scope,
        gateway: Gateway,
        clock: Clock,
        delays: dict[str, int],
    ) -> None:
        self.request = attempt.request
        self.upload = listen(self.request, candidate.policy, attempt.phase, delays["partial"])
        self.direct = candidate.fast(self.upload.text)
        self._requests = requests
        self._session = session
        self._scope = scope
        self._gateway = gateway
        self._clock = clock
        self._delays = delays
        self._segments: parts.Segments[parts.Segment] = parts.SplitText(
            candidate.first_min, candidate.first_force
        )
        self._speaker: parts.Speaker[parts.Segment] = parts.DelayedSpeaker(
            clock, delays, candidate.pooled
        )
        self._first: parts.Segment | None = None
        self._last_text: int | None = None
        self.stream_end_us: int | None = None
        self.proposed_at: int | None = None
        self.text = ""
        self.calls: list[Call] = []
        self.characters = 0

    @property
    def applicable(self) -> tuple[str, ...]:
        if self.direct:
            return HEARD + SPOKEN
        # A tool proposal carries no text. The gateway adds the marker if text comes anyway.
        return HEARD + (MODEL[:1] if self.request.tool else MODEL) + SPOKEN

    @property
    def first_characters(self) -> int | None:
        return None if self._first is None else len(self._first.text)

    async def __call__(self, fence: Fence) -> str:
        await self._hear(fence)
        if self.direct:
            self._say(fence, self._segments.feed(self.request.answer.reply))
        else:
            await self._ask(fence)
        self._say(fence, self._segments.finish())
        return "end"

    async def _hear(self, fence: Fence) -> None:
        start = self._clock.now
        await wait_until(self._clock, start + 20_000)
        self._session.mark(fence, "server_packet_received")
        self._session.mark(fence, "server_first_usable_pcm", sample=0)
        await wait_until(self._clock, start + self.upload.decided_us)
        speech_end = self.upload.endpoint.speech_end
        last = None if speech_end is None else speech_end - 1
        self._session.mark(fence, "server_endpoint_decided", sample=last)
        await self._clock.delay(self._delays["asr_final"])
        self._session.mark(fence, "server_asr_final")

    async def _ask(self, fence: Fence) -> None:
        prompt = Prompt(self._scope, fence, self.upload.text, self._requests.context)
        proposed: tuple[ToolCall, ...] = await self._gateway.stream(
            self._session, fence, prompt, self._heard_text, self._requests.offered(self.request)
        )
        if self._last_text is not None:
            self.stream_end_us = self._clock.now - self._last_text
        # Compared with the label and dropped. Nothing here can carry out a proposal.
        self.calls = [Call(call.name, call.arguments) for call in proposed]
        if proposed:
            self.proposed_at = self._clock.now
        if proposed and not self.text:
            self._say(fence, self._segments.feed(self.request.answer.reply))

    def _heard_text(self, fence: Fence, text: str) -> bool:
        self.text += text
        self._last_text = self._clock.now
        self._say(fence, self._segments.feed(text))
        return True

    def _say(self, fence: Fence, found: Sequence[parts.Segment]) -> None:
        for segment in found:
            self.characters += len(segment.text)
            if self._first is None:
                self._first = segment
                self._session.mark(fence, "server_first_speakable_segment")
                self._session.spawn(fence, self._speak)

    async def _speak(self, fence: Fence) -> None:
        assert self._first is not None
        async with self._speaker.speak(self._session, fence, self._first) as audio:
            await parts.first_packet(self._session, fence, audio, self._clock, self._delays["opus"])

    @property
    def reply_class(self) -> str:
        """The corpus admits only tool, other or unknown for a tool fixture."""
        if self.request.tool:
            return "tool" if self.calls and not self.direct else "other"
        return "direct" if self.direct else "other" if self.calls else "ordinary"

    def observed(self, attempt: Attempt, session: Session, cold: bool) -> Observed:
        marks = session.trace.markers
        written = marks.get("server_socket_write") is not None
        aborted = marks.get("server_abort_received") is not None
        ok = written and not aborted and not self.upload.split
        expired = bool(session.trace.counters.get("timeouts"))
        final = self.upload.decided_us + self._delays["asr_final"]
        seen = not self.upload.split and self.upload.partial_us <= final
        dispatched = marks.get("server_reply_dispatched")
        path = "cold" if cold else "tool" if self.request.tool else "ordinary"
        return Observed(
            attempt,
            "fast_path" if self.direct else path,
            self.reply_class,
            self.upload,
            "ok" if ok else "expired" if expired else "failed",
            is_correct(self.request, self.direct, self.text, self.calls),
            session.trace.snapshot(),
            self.upload.partial_us - self.upload.vad_end_us if seen else None,
            self.stream_end_us,
            # Markers count from 1.
            None
            if self.proposed_at is None or dispatched is None
            else self.proposed_at + 1 - dispatched,
            self.characters,
            self.first_characters,
        )


@asynccontextmanager
async def _scripted(
    pool: parts.ScriptedPool, model: str, service: Service, clock: Clock
) -> AsyncIterator[Gateway]:
    async with TaskGroup() as jobs:
        config = Config("https://double.invalid/chat", model, "synthetic")
        yield Gateway(config, service.access, clock, cast(Any, pool), jobs)


def _accepted(turn: Turn | None, booked: int) -> bool:
    """A missing report books the whole reserve, a request that was never sent nothing.
    A report of exactly the reserve looks like a missing one and is refused with it."""
    return turn is None or turn.direct or 0 < booked < ATTEMPT_UNITS


async def run_candidate(
    candidate: Candidate,
    attempts: Sequence[Attempt],
    requests: Requests,
    clock: Clock,
    budget: Budget,
    done: list[Observed],
    permit: Permit | None = None,
    pool: parts.ScriptedPool | None = None,
) -> None:
    """Keep one session. A failed turn ends it and the next attempt opens another.

    Post: done has the attempts in order, each once, as soon as it is over. Fewer only if the
    budget cannot cover the next one or is stopped. With a permit it stops at the first model
    attempt without accepted usage, which includes one that never reached the gateway.
    """
    if permit is not None and budget.left > permit.cap_units:
        raise LiveRefused("the budget exceeds the spend cap")
    pool = pool or parts.ScriptedPool(clock)
    pending = deque(attempts)
    # Above, not equal: the admission of the session costs one unit.
    while pending and not budget.stopped and budget.left > ATTEMPT_UNITS:
        # The service's own clocks stand still, so its quota window never refills.
        service = Service(device=budget.left, household=budget.left)
        admission = service.admitted("sim")
        principal = admission.principal
        assert isinstance(principal, SimPrincipal)
        wire = parts.Wire(clock)
        session = Session(wire, clock, admission, service.access.is_current, 20, 512)

        def left(service: Service = service) -> int:
            return service.directory.inspect_household_usage("south").free

        # Only a real pool has a connection to open.
        cold = permit is not None
        turn: Turn | None = None
        before = left()

        opened = (
            _scripted(pool, candidate.model, service, clock)
            if permit is None
            else open_model(permit, candidate.model, service.access, clock)
        )
        try:
            async with opened as gateway, session.open():
                for number in range(1, len(pending) + 1):
                    if left() < ATTEMPT_UNITS:
                        break
                    before = left()
                    attempt = pending.popleft()
                    delays = attempt.draw(candidate.delays)
                    request = attempt.request
                    pool.prepare(candidate.answers.get(request.fixture, request.answer), delays)
                    turn = Turn(
                        attempt,
                        candidate,
                        requests,
                        session,
                        principal.scope,
                        gateway,
                        clock,
                        delays,
                    )
                    wire.send_us = delays["send"]
                    wire.ended.clear()
                    session.start(number, turn, "cancel", applicable=turn.applicable)
                    await wire.ended.wait()
                    done.append(turn.observed(attempt, session, cold))
                    cold = cold and turn.direct
                    if done[-1].trace["markers"]["server"].get("server_abort_received"):
                        break
                    if not await session.settled():
                        break
                    if permit is not None and not _accepted(turn, before - left()):
                        break
            # Every reservation is settled now, that of an aborted attempt too.
            budget.stopped = permit is not None and not _accepted(turn, before - left())
        finally:
            budget.left = left()


async def drive[T](clock: VirtualClock, work: Coroutine[Any, Any, T]) -> T:
    """Advance virtual time until the work is done. Pass its failure on."""
    task = create_task(work)
    try:
        await clock.pump(task.done)
        return await task
    finally:
        task.cancel()
