"""A turn that says one sentence of ours and asks neither the recognizer nor the model.

It is a turn of SV-017 in everything else, so the device sees nothing new: an upload is taken up
to its end, which the local VAD decides, and then the reply comes. Afterwards the robot rests.
"""

from typing import Self

from mikrobi.dialogue.turn.capture import Capture
from mikrobi.dialogue.turn.ports import Cancel, Next, Role, Wire
from mikrobi.dialogue.turn.turn import Dialogue, Turn
from mikrobi.media.endpoint.decide import Reason
from mikrobi.media.endpoint.policy import Moment
from mikrobi.providers.tts.text import Segment


class _Unheard:
    """Takes the audio of the upload, which nobody gets."""

    hypothesis = None

    def feed(self, pcm: bytes) -> bool:
        return True

    async def finish(self, *, voiced_us: int, since_reply_us: int | None = None) -> "_Unheard":
        return self

    text = ""


class Notice(Turn[Segment]):
    def __init__(
        self, talk: Dialogue[Segment], wire: Wire, capture: Capture | None, words: str
    ) -> None:
        super().__init__(talk, wire, capture)
        self._words = words

    @classmethod
    def of_upload(cls, talk: Dialogue[Segment], wire: Wire, words: str, manual: bool) -> Self:
        capture = Capture(talk.clock, talk.listener(manual, Moment()), manual=manual)
        return cls(talk, wire, capture, words)

    async def _converse(self, capture: Capture) -> str:
        capture.connect(_Unheard())
        self._timers.append(self._talk.jobs.create_task(self._watch(capture, self._clock.now)))
        await self._signal.until(lambda: capture.end is not None)
        self._limit_silence()
        assert capture.end is not None
        if capture.end.reason is Reason.GAP:
            self._session.cancel(self._fence, self._wire.cancel(Cancel.MEDIA_GAP))
            raise RuntimeError("missing upload")
        self._session.mark(self._fence, "server_endpoint_decided", sample=capture.end.speech_end)
        return await self._canned(Role.ANSWER, (), Next.IDLE)

    async def _canned(
        self, kind: Role, choices: tuple[str, ...], following: Next, *, kept: bool = False
    ) -> str:
        """Also in place of a greeting."""
        return await super()._canned(kind, (self._words,), Next.IDLE)
