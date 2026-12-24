"""Provider doubles that keep the contracts of SV-012, SV-014 and SV-015."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Functions, GatewayError, ToolCall
from mikrobi.providers.tts.text import Style
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

CHAR_SAMPLES = 1200  # 50 ms


@dataclass(frozen=True)
class Words:
    text: str
    covered_us: int


@dataclass(frozen=True)
class Transcript:
    text: str


@dataclass
class Ears:
    """The recognizer. `partials` are due when the audio reaches their time."""

    clock: Clock
    text: str = ""
    partials: list[tuple[int, str]] = field(default_factory=list)
    lag_us: int = 0
    """How long ago the last recognized word of a partial ended."""
    late_us: int = 0
    fails: bool | str = False
    """`returns` gives a result after the fence."""
    pcm: bytearray = field(default_factory=bytearray)
    calls: list[tuple[int, int | None]] = field(default_factory=list)
    ended: int = 0

    def __call__(self, session: Session, fence: Fence) -> "Upload":
        self.pcm.clear()
        return Upload(self, session, fence)


class Upload:
    def __init__(self, ears: Ears, session: Session, fence: Fence) -> None:
        self.ears, self.session, self.fence = ears, session, fence
        self.finished = asyncio.Event()
        assert session.on_cancel(fence, "asr", lambda _: None)
        assert session.spawn(fence, self.run)

    async def run(self, fence: Fence) -> None:
        """Like the real one, this child ends only with finish() or the fence."""
        await self.finished.wait()
        self.ears.ended += 1

    @property
    def hypothesis(self) -> Words | None:
        reached = len(self.ears.pcm) * 1000 // 32
        due = [
            Words(text, at - self.ears.lag_us) for at, text in self.ears.partials if at <= reached
        ]
        return due[-1] if due else None

    def feed(self, pcm: bytes) -> bool:
        assert not self.finished.is_set()
        self.ears.pcm += pcm
        return True

    async def finish(self, *, voiced_us: int, since_reply_us: int | None = None) -> Transcript:
        self.ears.calls.append((voiced_us, since_reply_us))
        await self.ears.clock.delay(self.ears.late_us)
        if self.ears.fails:
            self.session._fail(self.fence)
            if self.ears.fails == "returns":
                return Transcript(self.ears.text)
            raise RuntimeError("recognition failed")
        self.finished.set()
        self.session.mark(self.fence, "server_asr_final")
        return Transcript(self.ears.text)


type Step = str | int


@dataclass
class Brain:
    """The gateway. A step is text, or a delay in microseconds."""

    clock: Clock
    steps: tuple[Step, ...] = ("Jó napot!",)
    refusals: int = 0
    failure: str = ""
    """After the fence `error` raises, `cancelled` leaves only the cancellation, and
    `returns` ends as if nothing had happened."""
    calls: tuple[ToolCall, ...] = ()
    prompts: list[Prompt] = field(default_factory=list)
    offered: Functions = ()
    refused: int = 0
    emit: Callable[[Fence, str], bool] | None = None

    async def stream(
        self,
        session: Session,
        fence: Fence,
        prompt: Prompt,
        emit: Callable[[Fence, str], bool],
        functions: Functions = (),
    ) -> tuple[ToolCall, ...]:
        assert session.live(fence) and prompt.fence is fence
        if self.refused < self.refusals:
            self.refused += 1
            raise GatewayError("gateway busy")
        self.prompts.append(prompt)
        self.emit = emit
        self.offered = functions
        hook = session.on_cancel(fence, "model", lambda _: None)
        assert hook, "one attempt per turn"
        session.mark(fence, "server_reply_dispatched")
        for step in self.steps:
            if isinstance(step, int):
                await self.clock.delay(step)
            elif not emit(fence, step):
                raise GatewayError("gateway failed")
        if self.failure:
            session._fail(fence)
            if self.failure == "cancelled":
                await asyncio.sleep(0)
            if self.failure == "returns":
                return ()
            raise GatewayError("gateway failed")
        hook.release()
        return self.calls


@dataclass(frozen=True)
class Phrase:
    text: str
    sentence_end: bool = True
    emoji: str | None = None


class Cutter:
    """One segment per sentence, and one per clause before a semicolon."""

    def __init__(self) -> None:
        self._rest = ""

    def feed(self, text: str) -> list[Phrase]:
        self._rest += text
        cut: list[Phrase] = []
        while ends := [i for i, c in enumerate(self._rest[:-1]) if c in ".!?;"]:
            cut.append(self._phrase(self._rest[: ends[0] + 1]))
            self._rest = self._rest[ends[0] + 1 :]
        return cut

    def finish(self) -> list[Phrase]:
        rest, self._rest = self._rest, ""
        return [self._phrase(rest)] if rest.strip() else []

    @staticmethod
    def _phrase(text: str) -> Phrase:
        return Phrase(text.strip(), not text.endswith(";"))


class SpeechError(Exception):
    pass


@dataclass(frozen=True)
class Sound:
    pcm: bytes
    final: bool = False


@dataclass
class Mouth:
    """The synthesizer. Faults apply to segments that contain their key."""

    clock: Clock
    opening_us: int = 0
    refusals: dict[str, int] = field(default_factory=dict)
    faults: dict[str, str] = field(default_factory=dict)
    """mute: no samples, cut: no final part, open or read: fails there,
    hang: never opens, late: gives a part after the fence."""
    gaps: dict[str, tuple[int, int]] = field(default_factory=dict)
    """From this part on, each one of the segment takes so long (us)."""
    part: int = CHAR_SAMPLES
    said: list[str] = field(default_factory=list)
    styles: list[Style] = field(default_factory=list)
    fillers: list[str] = field(default_factory=list)
    open: int = 0
    most: int = 0

    def gap(self, text: str) -> tuple[int, int]:
        return next((gap for key, gap in self.gaps.items() if key in text), (0, 0))

    def fault(self, text: str) -> str:
        return next((fault for key, fault in self.faults.items() if key in text), "")

    @asynccontextmanager
    async def speak(
        self, session: Session, fence: Fence, segment: Phrase, style: Style, *, filler: bool = False
    ) -> AsyncIterator[AsyncIterator[Sound]]:
        assert session.live(fence)
        for key, left in self.refusals.items():
            if key in segment.text and left:
                self.refusals[key] -= 1
                raise SpeechError("speech busy")
        (self.fillers if filler else self.said).append(segment.text)
        self.styles.append(style)
        self.open += 1
        self.most = max(self.most, self.open)
        try:
            await self.clock.delay(self.opening_us)
            if self.fault(segment.text) == "hang":
                await asyncio.Event().wait()
            if self.fault(segment.text) == "open":
                session._fail(fence)
                raise SpeechError("speech failed")
            yield Sounds(self, session, fence, segment.text)
        finally:
            self.open -= 1


class Sounds:
    def __init__(self, mouth: Mouth, session: Session, fence: Fence, text: str) -> None:
        self.session, self.fence, self.fault = session, fence, mouth.fault(text)
        self.left = 0 if self.fault == "mute" else len(text)
        self.mouth, self.given, self.gap = mouth, 0, mouth.gap(text)
        self.header = True

    def __aiter__(self) -> "Sounds":
        return self

    async def __anext__(self) -> Sound:
        await asyncio.sleep(0)
        assert self.session.live(self.fence)
        if self.header:  # A network chunk may carry less than one sample.
            self.header = False
            return Sound(b"")
        if self.gap[1] and self.given >= self.gap[0]:
            await self.mouth.clock.delay(self.gap[1])
        self.given += 1
        if self.fault == "late":
            self.session._fail(self.fence)
        if self.left:
            self.left -= 1
            return Sound(b"\1\0" * self.mouth.part)
        if self.fault == "read":
            self.session._fail(self.fence)
            raise SpeechError("speech failed")
        if self.fault in ("cut", "over"):
            raise StopAsyncIteration
        self.fault = "over"
        return Sound(b"", final=True)
