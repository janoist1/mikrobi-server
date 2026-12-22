"""Values and the port that every recognizer implements. Text never appears in a repr or error."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import Protocol

from mikrobi.identity.principals import Redacted

# 16 kHz mono signed 16 bit PCM.
BYTES_PER_MS = 32


class Failure(StrEnum):
    """Safe to log. The provider's own details never leave its adapter."""

    REFUSED = "refused"
    BUSY = "busy"
    LOST = "lost"
    LIMIT = "limit"
    STALLED = "stalled"
    PROVIDER = "provider"
    FENCED = "fenced"


class RecognitionError(Exception):
    """A fixed diagnostic. Raise it `from None` when a provider error is at hand."""

    def __init__(self, failure: Failure) -> None:
        super().__init__(failure.value)
        self.failure = failure


class Kind(Enum):
    PARTIAL = "partial"
    FINAL = "final"
    ENDED = "ended"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, repr=False)
class Event(Redacted):
    """`covered_us` is the position in this attempt's audio that the text reaches. Every adapter
    states it, because an event that does not reach past the last FINAL counts as its repeat.

    A FINAL without text closes a segment in which nothing was understood.
    """

    kind: Kind
    text: str
    covered_us: int


ENDED = Event(Kind.ENDED, "", 0)
FAILED = Event(Kind.FAILED, "", 0)


type Emit = Callable[[Event], None]


class Recognizer(Protocol):
    """One turn. At most two attempts, one after the other.

    Pre: begin, write*, end. Begin again only after ENDED. Calls never overlap.
    Post: end leads to one ENDED, unless FAILED or close comes first. ENDED
    means that the attempt holds no provider resource that a second attempt
    would duplicate.
    Inv: events of one attempt are emitted in provider order, from any thread.
    A raised exception is a failure of the turn. It must not carry text.
    A cancelled call ends without waiting for anything. It is cancelled only once.
    """

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        """Open an attempt. Return once it can take audio."""
        ...

    async def write(self, pcm: bytes) -> None:
        """Return only when the recognizer owns the audio, so that no other queue hides lag."""
        ...

    async def end(self) -> None:
        """Mark the end of the audio. Results may still follow."""
        ...

    def close(self) -> None:
        """Release everything without waiting. Idempotent, also before begin."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class Hypothesis(Redacted):
    """What is known so far. Fresh when `covered_us` reaches the end of the speech, or when
    `updated_us` is long enough ago. The endpoint owner judges both."""

    text: str
    final: bool
    covered_us: int
    updated_us: int


@dataclass(frozen=True, slots=True, repr=False)
class Result(Redacted):
    """The one outcome of a turn. Empty text means that nothing was understood.

    Not `final` means that the provider missed its window and a partial stands in, at least for
    the last words. Text that the provider itself finalized is final, even if ENDED never came.
    """

    text: str
    final: bool
    covered_us: int
    retried: bool
