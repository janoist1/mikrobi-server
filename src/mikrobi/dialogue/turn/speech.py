"""Segments to one PCM stream, synthesized one segment ahead and pulled by the player."""

from asyncio import CancelledError, Event, Task, current_task
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable

from mikrobi.dialogue.turn.history import Spoken
from mikrobi.dialogue.turn.ports import Part, Segment, Voice, Wire
from mikrobi.providers.tts.text import Style
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

OPEN_REQUESTS = 2
# How long to repeat a refused request. The slot of an aborted turn frees when
# its transport is lost, which is normally within milliseconds.
PATIENCE_US = 1_000_000
RETRY_US = 100_000
SILENCE = bytes(4_800)  # 100 ms.
FILLER_AHEAD = 4 * 48_000  # Bytes, 4 s. Longer than any of our phrases.


class Refused(Exception):
    """The provider took no request for these words. The turn is still usable."""


class Signal:
    """Something in the turn changed. Every waiter then checks its own condition."""

    def __init__(self) -> None:
        self._event = Event()

    def notify(self) -> None:
        self._event.set()
        self._event = Event()

    async def until(self, reached: Callable[[], bool]) -> None:
        while not reached():
            await self._event.wait()


class Patience:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._end = clock.now + PATIENCE_US

    async def again(self) -> bool:
        """Wait a little. False when the time is up."""
        if self._clock.now >= self._end:
            return False
        await self._clock.delay(RETRY_US)
        return True


class Line[S: Segment]:
    """One segment on its way: waiting, then open or refused, then done."""

    def __init__(self, segment: S, beside: bool | None = None) -> None:
        self.segment = segment
        self.beside = beside
        self.parts: AsyncIterator[Part] | None = None
        self.refused = False
        self.done = False
        self.sounded = False

    def answered(self) -> bool:
        return self.parts is not None or self.refused


class Speaker[S: Segment]:
    """All synthesis of one turn.

    Inv: requests open in the order of the lines, at most two at a time.
    Each is a child of the turn and ends when its line is done.
    """

    def __init__(
        self,
        session: Session,
        clock: Clock,
        fence: Fence,
        voice: Voice[S],
        signal: Signal,
        style: Style,
    ) -> None:
        self.clock = clock
        self.style = self._usual = style
        """`style` is that of the answer. The provider gets its rate. The pauses are ours, because
        inside of its sound nobody could tell where the words of a sentence end. A filler keeps
        the usual style."""
        self._session = session
        self._fence = fence
        self._voice = voice
        self._signal = signal
        self._waiting: deque[Line[S]] = deque()
        self._open = 0

    def request(self, line: Line[S]) -> None:
        self._waiting.append(line)
        self._advance()

    def _advance(self) -> None:
        while self._waiting and self._open < OPEN_REQUESTS:
            line = self._waiting.popleft()
            self._open += 1

            async def speak(fence: Fence, line: Line[S] = line) -> None:
                await self._speak(fence, line)

            self._session.spawn(self._fence, speak)

    async def _speak(self, fence: Fence, line: Line[S]) -> None:
        patience = Patience(self.clock)
        while line.parts is None and not (line.refused or line.done):
            try:
                async with self._voice.synthesizer.speak(
                    self._session, fence, line.segment, Style(self.style.rate)
                ) as parts:
                    line.parts = parts
                    self._signal.notify()
                    await self._signal.until(lambda: line.done)
            except self._voice.refusal:
                line.refused = not await patience.again()
        self._leave()

    def _leave(self) -> None:
        self._open -= 1
        # A provider that fails fences the turn in this very step. The cancellation comes later.
        if self.live():
            self._signal.notify()
            self._advance()

    def live(self) -> bool:
        return self._session.live(self._fence)

    def fill(self, filler: "Filler[S]") -> None:
        """Pre: no line was requested yet, so a request is free."""
        self._open += 1

        async def read(fence: Fence) -> None:
            filler.reader = current_task()
            try:
                await self._read(fence, filler)
            except CancelledError:
                if not filler.over:  # Not withdrawn, so this is the fence.
                    raise
            filler.over = True
            self._leave()

        self._session.spawn(self._fence, read)

    async def _read(self, fence: Fence, filler: "Filler[S]") -> None:
        for segment in filler.segments:
            if filler.over:
                return
            try:
                async with self._voice.synthesizer.speak(
                    self._session, fence, segment, Style(self._usual.rate), filler=True
                ) as parts:
                    while (part := await anext(parts, None)) and not part.final:
                        await filler.offer(segment, part.pcm)
            except self._voice.refusal:
                return  # Nobody misses a filler.


class Filler[S: Segment]:
    """A phrase that bridges the wait, and its PCM iterator for Wire.play.

    Inv: it never holds up the answer and cannot fail it. It is read ahead as a
    whole, FILLER_AHEAD at most. When the answer begins, withdraw() ends the
    request in that step. What was read may still be played, never waited for.
    """

    def __init__(self, segments: Iterable[S], wire: Wire, signal: Signal) -> None:
        self.segments = tuple(segments)
        self.reader: Task[None] | None = None
        self.over = False
        """No PCM comes any more."""
        self._wire = wire
        self._signal = signal
        self._parts: deque[tuple[S, bytes]] = deque()
        self._ahead = 0
        self._samples = 0
        self._sounding: S | None = None

    async def offer(self, segment: S, pcm: bytes) -> None:
        if pcm:
            size = len(pcm)
            await self._signal.until(lambda: self._ahead + size <= FILLER_AHEAD)
            self._parts.append((segment, pcm))
            self._ahead += size
            self._signal.notify()

    def withdraw(self) -> None:
        if not self.over:
            self.over = True
            if self.reader is not None:
                self.reader.cancel()
            self._signal.notify()

    async def ready(self) -> bool:
        await self._signal.until(lambda: bool(self._parts) or self.over)
        return bool(self._parts)

    def __aiter__(self) -> "Filler[S]":
        return self

    async def __anext__(self) -> bytes:
        if not await self.ready():
            raise StopAsyncIteration
        segment, pcm = self._parts.popleft()
        self._ahead -= len(pcm)
        self._signal.notify()
        if segment is not self._sounding:
            self._sounding = segment
            self._wire.cue(self._samples, segment.emoji, segment.text)
        self._samples += len(pcm) // 2
        return pcm


class Script[S: Segment]:
    """The lines of one playback stream, and the PCM iterator for Wire.play.

    Pre: add() in order, finish() after the last one, start() before the pull.
    Post: every sample of every line, or an exception. Never a shorter stream.
    `waiting_since` tells since when the player has been waiting for PCM.
    """

    def __init__(
        self,
        speaker: Speaker[S],
        wire: Wire,
        signal: Signal,
        spoken: Spoken | None = None,
    ) -> None:
        self._speaker = speaker
        self._wire = wire
        self._signal = signal
        self._spoken = spoken
        self._lines: deque[Line[S]] = deque()
        self._first: tuple[Line[S] | None, bytes] | None = None
        self._pause = 0  # Bytes of silence before the next line.
        self._samples = 0
        self.waiting_since: int | None = None
        self.begun = False
        self.complete = False

    def add(self, segment: S, *, beside: bool | None = None) -> None:
        """`beside` is for the words of a tool, and True if the whole reply is about it."""
        self.begun = True
        line = Line(segment, beside)
        self._lines.append(line)
        self._speaker.request(line)
        self._signal.notify()

    def finish(self) -> None:
        self.complete = True
        self._signal.notify()

    async def start(self) -> bool:
        """Wait for the first PCM. False means that the whole script is silent."""
        try:
            self._first = await self._pull()
        except Refused:
            for line in self._lines:
                line.done = True
            self._signal.notify()
            raise
        return self._first is not None

    def __aiter__(self) -> "Script[S]":
        return self

    async def __anext__(self) -> bytes:
        self.waiting_since = self._speaker.clock.now
        chunk, self._first = self._first or await self._pull(), None
        self.waiting_since = None
        if chunk is None:
            if self._spoken is not None:
                self._spoken.close()
            raise StopAsyncIteration
        line, pcm = chunk
        if line is not None and not line.sounded:
            line.sounded = True
            if line.beside is not None:
                self._wire.beside(whole=line.beside)
            self._wire.cue(self._samples, line.segment.emoji, line.segment.text)
        self._samples += len(pcm) // 2
        return pcm

    async def _pull(self) -> tuple[Line[S] | None, bytes] | None:
        """The line is None for the silence between two of them."""
        while True:
            if self._pause and (self._lines or not self.complete):
                silence = SILENCE[: self._pause]
                self._pause -= len(silence)
                return None, silence
            await self._signal.until(lambda: bool(self._lines) or self.complete)
            if not self._lines:
                return None
            line = self._lines[0]
            await self._signal.until(line.answered)
            if line.parts is None:
                raise Refused
            part = await anext(line.parts, None)
            if part is None or not self._speaker.live():
                raise RuntimeError("incomplete speech")
            if part.pcm:
                return line, part.pcm
            if part.final:
                self._end(line)

    def _end(self, line: Line[S]) -> None:
        self._lines.popleft()
        line.done = True
        self._signal.notify()
        if self._spoken is not None and line.sounded:
            self._wire.words_end(self._samples)
            if line.beside is not None:
                self._spoken.beside(whole=line.beside)
            self._spoken.say(self._samples, line.segment.text, line.segment.sentence_end)
            if line.segment.sentence_end:
                self._pause = self._speaker.style.pause_ms * 48
