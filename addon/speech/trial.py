"""The one budget of a trial, and the meters that charge it before a provider is asked."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol

from mikrobi.providers.asr.ports import (
    BYTES_PER_MS,
    Emit,
    Failure,
    RecognitionError,
    Recognizer,
)
from mikrobi.providers.tts.ports import PLAIN, Audio, SpeechError, Synthesizer
from mikrobi.providers.tts.text import Segment, Style
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

SENDS = 2
"""How often one segment may be written: SV-015 repeats it once if the connection drops."""


class Allowance(Protocol):
    """What talk.py and the meters ask before a provider is paid. Trial is that of one run."""

    @property
    def closed(self) -> bool:
        """No turn may start."""
        ...

    @property
    def may_ask(self) -> bool:
        """A turn that has started may ask the model. If not, it says the notice in its place."""
        ...

    def start_turn(self) -> None: ...

    def recognize(self, pcm: bytes) -> bool:
        """Charge the audio, or refuse it as a whole."""
        ...

    def synthesize(self, chars: int) -> bool: ...

    def unspoken(self, chars: int) -> None:
        """Take back a charge whose text no provider got."""
        ...

    def notice(self) -> str | None:
        """What to say in place of a turn that may not start, or of the model's answer, with the
        money for it. None says nothing."""
        ...

    def refused(self) -> str | None:
        """notice() for a turn that has started and may not ask the model."""
        ...


class Trial:
    """Pre: one object for all sessions of a trial, on their loop. Its length starts here.

    Inv: a charge comes before the provider gets what it pays for, and one that
    does not fit is refused as a whole. So no limit is ever exceeded, whatever
    reconnects or runs at the same time.
    Post: `over` stays true from the first exhausted limit or refused charge on.
    No turn starts then. A turn that already runs may use what is left.

    turns               Turns that start. Each asks the model at most once.
    length_us           From the creation on.
    recognized_us       Audio sent to recognition. A retry sends it again.
    synthesized_chars   Text sent to synthesis, fillers and fixed phrases
                        included. Each segment is charged SENDS times, because
                        nothing tells whether SV-015 had to repeat it. So about
                        half of the limit is heard. Markup is not counted.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        turns: int,
        length_us: int,
        recognized_us: int,
        synthesized_chars: int,
    ) -> None:
        """No defaults, so that nobody runs providers without having chosen the limits."""
        limits = (turns, length_us, recognized_us, synthesized_chars)
        if any(type(limit) is not int or limit < 1 for limit in limits):
            raise ValueError("a trial needs positive limits")
        self._clock = clock
        self._until = clock.now + length_us
        self._audio = recognized_us * BYTES_PER_MS // 1_000
        self._refused = False
        self.turns_left = turns
        self.synthesized_chars_left = synthesized_chars

    @property
    def recognized_us_left(self) -> int:
        return self._audio * 1_000 // BYTES_PER_MS

    @property
    def over(self) -> bool:
        return (
            self._refused
            or self._clock.now >= self._until
            or min(self.turns_left, self._audio, self.synthesized_chars_left) < 1
        )

    @property
    def closed(self) -> bool:
        return self.over

    @property
    def may_ask(self) -> bool:
        return True

    def start_turn(self) -> None:
        self.turns_left -= 1

    def recognize(self, pcm: bytes) -> bool:
        fits = len(pcm) <= self._audio
        if fits:
            self._audio -= len(pcm)
        self._refused = self._refused or not fits
        return fits

    def synthesize(self, chars: int) -> bool:
        fits = chars <= self.synthesized_chars_left
        if fits:
            self.synthesized_chars_left -= chars
        self._refused = self._refused or not fits
        return fits

    def unspoken(self, chars: int) -> None:
        self.synthesized_chars_left += chars

    def notice(self) -> str | None:
        return None

    def refused(self) -> str | None:
        return None


class MeteredRecognizer:
    """A write beyond the trial fails the turn."""

    def __init__(self, recognizer: Recognizer, trial: Allowance) -> None:
        self._recognizer = recognizer
        self._trial = trial

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        await self._recognizer.begin(phrases, emit)

    async def write(self, pcm: bytes) -> None:
        if not self._trial.recognize(pcm):
            raise RecognitionError(Failure.LIMIT)
        await self._recognizer.write(pcm)

    async def end(self) -> None:
        await self._recognizer.end()

    def close(self) -> None:
        self._recognizer.close()


class MeteredSynthesizer:
    """A segment beyond the trial is refused. The dialogue then ends the turn visibly."""

    def __init__(self, synthesizer: Synthesizer, trial: Allowance) -> None:
        self._synthesizer = synthesizer
        self._trial = trial

    @asynccontextmanager
    async def speak(
        self,
        session: Session,
        fence: Fence,
        segment: Segment,
        style: Style = PLAIN,
        *,
        filler: bool = False,
    ) -> AsyncIterator[AsyncIterator[Audio]]:
        chars = SENDS * len(segment.text)
        if not self._trial.synthesize(chars):
            raise SpeechError("trial over")
        entered = False
        try:
            async with self._synthesizer.speak(
                session, fence, segment, style, filler=filler
            ) as audio:
                entered = True
                yield audio
        except SpeechError:
            # SV-015: a refusal with a live fence has requested nothing. It is retried.
            # A request that failed has fenced the turn, and may be billed.
            if not entered and session.live(fence):
                self._trial.unspoken(chars)
            raise
