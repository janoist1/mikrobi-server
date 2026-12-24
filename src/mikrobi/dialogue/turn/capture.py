"""One upload: recognizer and endpoint hear the same samples in the same order."""

from collections.abc import Iterable

from mikrobi.dialogue.turn.ports import Audio, Listener, Recognition
from mikrobi.language.text import words
from mikrobi.media.endpoint.decide import ONSET_WINDOWS, Endpoint, Heard, Reason, Window
from mikrobi.media.endpoint.kind import Kind
from mikrobi.sessions.core.ports import Clock

RATE = 16_000
NO_SPEECH_SAMPLES = 8 * RATE
# The turn's coroutine starts a few loop passes after the upload. More is a fault.
EARLY_BYTES = 800 * RATE // 1000 * 2


def microseconds(samples: int) -> int:
    return samples * 1_000_000 // RATE


class Capture:
    """Pre: hear() in stream order, then at most one stop(). Both are synchronous.

    Post: `end` is the one decision. Later input changes nothing.
    Inv: only received audio moves the position, so a stalled network never
    looks like silence. Audio that comes before the recognizer waits for it.
    The first `called` samples hold the end of the wake phrase. Their sound is no
    speech, so the time to start a question does not run out. Words in them count.
    `no_speech` samples without any voice end the upload.
    """

    def __init__(
        self,
        clock: Clock,
        listener: Listener,
        *,
        manual: bool,
        called: int = 0,
        no_speech: int = NO_SPEECH_SAMPLES,
    ) -> None:
        self.manual = manual
        self._called = called
        self.no_speech = no_speech
        self.end: Endpoint | None = None
        self.samples = 0
        self.voiced_samples = 0
        self.speech = False
        self.voiced_at: int | None = None
        self.last_voiced_at: int | None = None
        self._clock = clock
        self._listener = listener
        self._recognition: Recognition | None = None
        self._early = bytearray()
        self._run = 0
        self._news_seen = ("", 0)

    def connect(self, recognition: Recognition) -> None:
        self._recognition = recognition
        if self._early:
            recognition.feed(bytes(self._early))
            self._early.clear()

    def hear(self, audio: Audio) -> Endpoint | None:
        """Return the decision only to the input that caused it."""
        if self.end is not None:
            return None
        self._feed(audio.pcm)
        self.end = self._judge(audio.windows)
        return self.end

    def stop(self, audio: Audio | None, windows: Iterable[Window]) -> None:
        if self.end is not None:
            return
        if audio is not None:
            self._feed(audio.pcm)
            windows = (*audio.windows, *windows)
        released = tuple(windows)
        for window in released:
            self._count(window)
        self.end = self._listener.stop(released)

    def _feed(self, pcm: bytes) -> None:
        self.samples += len(pcm) // 2
        if self._recognition is not None:
            self._recognition.feed(pcm)
        elif len(self._early) + len(pcm) > EARLY_BYTES:
            raise RuntimeError("no recognizer for the upload")
        else:
            self._early += pcm

    def _judge(self, windows: Iterable[Window]) -> Endpoint | None:
        if (heard := self._news()) and (end := self._listener.heard(heard)):
            return end
        for window in windows:
            voiced = window.voiced and window.start >= self._called
            if voiced == window.voiced:
                self._count(window)
            if end := self._listener.vad(window.start, window.end, voiced):
                return end
        # A voiced run may be the start of the first word.
        if self.manual or self.speech or self._run or self.samples < self.no_speech:
            return None
        return Endpoint(Reason.LIMIT, Kind.EMPTY, self.samples, None)

    def _news(self) -> Heard | None:
        hypothesis = self._recognition.hypothesis if self._recognition else None
        if hypothesis is None or (hypothesis.text, hypothesis.covered_us) == self._news_seen:
            return None
        self._news_seen = hypothesis.text, hypothesis.covered_us
        spoken = bool(words(hypothesis.text))
        self.speech = self.speech or spoken
        end = hypothesis.covered_us * RATE // 1_000_000 if spoken else 0
        # The text is that of the whole upload, so it always replaces the open one.
        return Heard(hypothesis.text, end)

    def _count(self, window: Window) -> None:
        if not window.voiced:
            self._run = 0
            return
        self._run += 1
        self.voiced_samples += window.end - window.start
        self.speech = self.speech or self._run >= ONSET_WINDOWS
        self.last_voiced_at = self._clock.now
        if self.voiced_at is None:
            self.voiced_at = self._clock.now
