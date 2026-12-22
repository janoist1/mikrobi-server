"""Segments to one PCM stream, synthesized one segment ahead and pulled by the player."""

from asyncio import Event
from collections import deque
from collections.abc import AsyncIterator, Callable

from mikrobi.dialogue.turn.history import Spoken
from mikrobi.dialogue.turn.ports import Part, Segment, Voice, Wire
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

OPEN_REQUESTS = 2
# How long to repeat a refused request. The slot of an aborted turn frees when
# its transport is lost, which is normally within milliseconds.
PATIENCE_US = 1_000_000
RETRY_US = 100_000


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

    def __init__(self, segment: S, *, filler: bool) -> None:
        self.segment = segment
        self.filler = filler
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
        self, session: Session, clock: Clock, fence: Fence, voice: Voice[S], signal: Signal
    ) -> None:
        self._session = session
        self._clock = clock
        self._fence = fence
        self._voice = voice
        self._signal = signal
        self._waiting: deque[Line[S]] = deque()
        self._open = 0

    def request(self, line: Line[S]) -> None:
        if not line.filler:
            self._session.mark(self._fence, "server_first_speakable_segment")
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
        patience = Patience(self._clock)
        while line.parts is None and not (line.refused or line.done):
            try:
                async with self._voice.synthesizer.speak(
                    self._session, fence, line.segment, filler=line.filler
                ) as parts:
                    line.parts = parts
                    self._signal.notify()
                    await self._signal.until(lambda: line.done)
            except self._voice.refusal:
                # After a failure the turn is fenced, and this wait is already cancelled.
                line.refused = line.filler or not await patience.again()
        self._open -= 1
        self._signal.notify()
        self._advance()


class Script[S: Segment]:
    """The lines of one playback stream, and the PCM iterator for Wire.play.

    Pre: add() in order, finish() after the last one, start() before the pull.
    Post: every sample of every line, or an exception. Never a shorter stream.
    """

    def __init__(
        self,
        speaker: Speaker[S],
        wire: Wire,
        signal: Signal,
        *,
        filler: bool = False,
        spoken: Spoken | None = None,
    ) -> None:
        self._speaker = speaker
        self._wire = wire
        self._signal = signal
        self._filler = filler
        self._spoken = spoken
        self._lines: deque[Line[S]] = deque()
        self._first: tuple[Line[S], bytes] | None = None
        self._samples = 0
        self.begun = False
        self.complete = False

    def add(self, segment: S) -> None:
        self.begun = True
        line = Line(segment, filler=self._filler)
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
        chunk, self._first = self._first or await self._pull(), None
        if chunk is None:
            if self._spoken is not None:
                self._spoken.close()
            raise StopAsyncIteration
        line, pcm = chunk
        if not line.sounded:
            line.sounded = True
            self._wire.cue(self._samples, line.segment.emoji, line.segment.text)
        self._samples += len(pcm) // 2
        return pcm

    async def _pull(self) -> tuple[Line[S], bytes] | None:
        while True:
            await self._signal.until(lambda: bool(self._lines) or self.complete)
            if not self._lines:
                return None
            line = self._lines[0]
            await self._signal.until(line.answered)
            if line.parts is None:
                raise Refused
            part = await anext(line.parts, None)
            if part is None:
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
            self._spoken.say(self._samples, line.segment.text, line.segment.sentence_end)
