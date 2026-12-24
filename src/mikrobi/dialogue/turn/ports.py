"""All glue to SV-012 to SV-015, SV-020 and SV-021. Their public types satisfy these protocols."""

from collections.abc import AsyncIterator, Callable, Coroutine, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from mikrobi.dialogue.prompt import Prompt
from mikrobi.media.endpoint.decide import Endpoint, Heard
from mikrobi.media.endpoint.decide import Window as Window
from mikrobi.providers.gateway.client import GatewayError as GatewayError
from mikrobi.providers.gateway.stream import ToolCall as ToolCall
from mikrobi.providers.tts.text import Style
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session

# The values are the words of protocol v1.


class Close(StrEnum):
    ENDPOINT = "endpoint"
    TIMEOUT = "timeout"


class Role(StrEnum):
    """The kind of a reply, and the role of a playback stream."""

    ANSWER = "answer"
    STORY = "story"
    FILLER = "filler"
    GREETING = "greeting"


class Outcome(StrEnum):
    OK = "ok"
    EMPTY = "empty"
    FAILED = "failed"


class Next(StrEnum):
    LISTEN = "listen"
    IDLE = "idle"
    SLEEP = "sleep"


class Cancel(StrEnum):
    TIMEOUT = "timeout"
    MEDIA_GAP = "media_gap"


class Wire(Protocol):
    """One turn on the wire, by SV-021.

    A control enters the session's ordered writer or the call raises. turn_end
    and cancel only encode. The adapter owns stream IDs, counts and encoding.
    It shortens transcripts and captions to the string limit of the protocol.
    """

    def close_upload(self, reason: Close) -> None:
        """Fence later upload and send listen_close with the accepted counts."""
        ...

    def transcript(self, text: str) -> None:
        """Send the final transcript."""
        ...

    def answers(self, question: str) -> None:
        """Keep the reply under this question instead of the transcript. Nothing is sent.

        With an empty question neither of them is kept.
        """
        ...

    def reply_begin(self, kind: Role) -> None: ...

    def cue(self, sample: int, emoji: str | None, caption: str) -> None:
        """A segment starts at this sample of the playing stream. Its PCM follows."""
        ...

    def beside(self, *, whole: bool) -> None:
        """What follows in this stream tells of a device. `whole`: so did all before it.

        May come again before each such segment. Only the first one counts.
        """
        ...

    def words_end(self, sample: int) -> None:
        """The words of the latest segment end here. Silence may follow before the next one."""
        ...

    async def play(
        self, role: Role, audio: AsyncIterator[bytes], progress: Callable[[int], None]
    ) -> int:
        """Commit media_begin, send all audio and media_end, and retire the stream.

        Return its valid samples once the device has drained it. Give progress
        every validated position that the device played, also the one in a
        `cancelled` after the fence. Any failure raises.
        """
        ...

    def turn_end(self, outcome: Outcome, following: Next) -> str: ...

    def cancel(self, reason: Cancel) -> str: ...


class Audio(Protocol):
    """Accepted upload and the VAD windows that it completed."""

    @property
    def pcm(self) -> bytes: ...

    @property
    def windows(self) -> tuple[Window, ...]: ...


class Listener(Protocol):
    """The endpoint decision of one upload, SV-013."""

    def vad(self, start: int, end: int, voiced: bool) -> Endpoint | None: ...

    def heard(self, result: Heard) -> Endpoint | None: ...

    def stop(self, windows: Iterable[Window]) -> Endpoint | None:
        """The device closed. These windows cannot decide anything any more."""
        ...


class Hypothesis(Protocol):
    @property
    def text(self) -> str: ...

    @property
    def covered_us(self) -> int:
        """Where the last recognized word ends, on the clock of the upload."""
        ...


class Result(Protocol):
    @property
    def text(self) -> str: ...


class Recognition(Protocol):
    """One upload. A failure has fenced the turn before it shows here."""

    @property
    def hypothesis(self) -> Hypothesis | None: ...

    def feed(self, pcm: bytes) -> bool: ...

    async def finish(self, *, voiced_us: int, since_reply_us: int | None = None) -> Result: ...


type Functions = tuple[dict[str, object], ...]
type Recognize = Callable[[Session, Fence], Recognition]


@dataclass(frozen=True, slots=True)
class GoOn:
    """The command is done, and the same sentence asks for a tale or its next part, for another
    tempo, or to say the last answer again (AGAIN). A bare confirmation has no question: nobody wants to hear it again.
    """

    question: str
    """What asks for it, without the command."""
    answer: str
    """What to say if there is no tale to tell and nothing to say again."""


type Command = Callable[[str], Coroutine[Any, Any, str | GoOn] | None]
"""Judges a question before the model gets it, without waiting. None if it is no command.
Otherwise the work, whose result is the whole spoken answer. It handles its own failures."""

type Look = Callable[[str], Coroutine[Any, Any, str] | None]
"""Judges a question for the model, without waiting. None if there is nothing to look up for it.
Otherwise the work, whose result the model is told. It handles its own failures and takes at most
a few seconds, during which a filler may play."""


class Gateway(Protocol):
    """At most one attempt per turn. GatewayError with a live fence is a refusal.

    It returns what the model proposes to do with `functions` (gateway interface 3).
    """

    async def stream(
        self,
        session: Session,
        fence: Fence,
        prompt: Prompt,
        emit: Callable[[Fence, str], bool],
        functions: Functions = (),
    ) -> tuple[ToolCall, ...]: ...


class Tools(Protocol):
    """What this conversation may do besides talking, SV-032. A proposal of the model is no order.

    Only run() may wait. It has every check, and is asked at most once per turn.
    """

    @property
    def functions(self) -> Functions: ...

    @property
    def size(self) -> int:
        """Bytes of the functions in the request to the model."""
        ...

    def settles(self, heard: str) -> bool:
        """At every question first. True if it only answers what run() asked back."""
        ...

    async def run(
        self, turn: int, live: Callable[[], bool], heard: str, calls: tuple[ToolCall, ...]
    ) -> str:
        """Do it and tell in the robot's language what is true now. Without calls: what settles() took."""
        ...

    def asked(self) -> None:
        """The device has played the whole reply, so a question in it was heard."""
        ...

    def forget(self) -> None:
        """The conversation went elsewhere. No later word answers an older question."""
        ...


class Segment(Protocol):
    @property
    def text(self) -> str: ...

    @property
    def sentence_end(self) -> bool: ...

    @property
    def emoji(self) -> str | None: ...


class Segmenter[S](Protocol):
    def feed(self, text: str) -> Iterable[S]: ...

    def finish(self) -> Iterable[S]: ...


class Part(Protocol):
    """24 kHz mono S16LE of one segment, at most 24,000 bytes (SV-016).

    Exactly one empty final part proves that the segment is complete.
    """

    @property
    def pcm(self) -> bytes: ...

    @property
    def final(self) -> bool: ...


class Speech(Protocol):
    async def __aenter__(self) -> AsyncIterator[Part]: ...

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: Any, /
    ) -> bool | None: ...


class Synthesizer[S](Protocol):
    def speak(
        self, session: Session, fence: Fence, segment: S, style: Style, *, filler: bool = False
    ) -> Speech: ...


@dataclass(frozen=True, slots=True)
class Voice[S: Segment]:
    """`refusal` is what the synthesizer raises. With a live fence nothing was requested."""

    segmenter: Callable[[], Segmenter[S]]
    synthesizer: Synthesizer[S]
    refusal: type[Exception]

    def segments(self, phrase: str) -> tuple[S, ...]:
        segmenter = self.segmenter()
        return (*segmenter.feed(phrase), *segmenter.finish())
