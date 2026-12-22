"""Provider-neutral speech output. The package contract states the rules."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from mikrobi.providers.tts.text import Segment, Style
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session

RATE = 24_000
PLAIN = Style()


class SpeechError(Exception):
    """Fixed diagnostic only. Never chain a transport error."""


@dataclass(frozen=True, slots=True, repr=False)
class Audio:
    """PCM of one segment from `sample` on. The final part is empty, at the total."""

    segment: int
    sample: int
    pcm: bytes
    final: bool = False


class Speech(Protocol):
    """One segment. Exit ends its request on every path."""

    async def __aenter__(self) -> AsyncIterator[Audio]: ...

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: Any, /
    ) -> bool | None: ...


class Synthesizer(Protocol):
    def speak(
        self,
        session: Session,
        fence: Fence,
        segment: Segment,
        style: Style = PLAIN,
        *,
        filler: bool = False,
    ) -> Speech:
        """Speak one segment of the live turn that owns the fence."""
