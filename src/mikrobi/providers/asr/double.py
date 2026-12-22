"""The deterministic recognizer. Results depend only on the script and on the audio heard."""

from collections import deque
from dataclasses import dataclass

from mikrobi.identity.principals import Redacted
from mikrobi.providers.asr.ports import (
    BYTES_PER_MS,
    Emit,
    Event,
    Failure,
    Kind,
    RecognitionError,
)


@dataclass(frozen=True, slots=True, repr=False)
class Script(Redacted):
    """One attempt. Each event is due once the audio reaches its `covered_us`, in this order.

    The end of the audio releases the rest and then `ending`. None never answers.
    """

    events: tuple[Event, ...] = ()
    ending: Kind | None = Kind.ENDED


class ScriptedRecognizer:
    """Follows the Recognizer port. Each begin takes the next script."""

    def __init__(self, *scripts: Script) -> None:
        self._scripts = deque(scripts)
        self._due: deque[Event] = deque()
        self._ending: Kind | None = None
        self._emit: Emit | None = None
        self._heard = 0
        self.closed = False

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        if self.closed or self._emit is not None or not self._scripts:
            raise RecognitionError(Failure.PROVIDER)
        script = self._scripts.popleft()
        self._due, self._ending = deque(script.events), script.ending
        self._emit, self._heard = emit, 0

    async def write(self, pcm: bytes) -> None:
        self._heard += len(pcm)
        self._release(self._heard * 1_000 // BYTES_PER_MS)

    async def end(self) -> None:
        self._release(None)
        emit, self._emit = self._require(), None
        if self._ending is not None:
            emit(Event(self._ending, "", 0))

    def close(self) -> None:
        self.closed = True
        self._emit = None

    def _require(self) -> Emit:
        if self._emit is None:
            raise RecognitionError(Failure.PROVIDER)
        return self._emit

    def _release(self, reached_us: int | None) -> None:
        emit = self._require()
        while self._due and (reached_us is None or self._due[0].covered_us <= reached_us):
            emit(self._due.popleft())
