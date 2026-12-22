"""The dialogue of one connection: SV-017 on the providers of the process, inside its trial.

    talk = open_talk(session, clock, jobs, scope, chosen, owner.context)
    Adapter(..., talk, ...)                    # it starts what listen() and greet() return

As addon/speech/path.py. Its Speech starts its turns itself, and here the adapter does.

Invariants
    A turn is charged before it asks a provider. Audio and text are charged on their way to one.
    Once the trial is over a new turn ends with cancel(timeout) and asks nobody. A turn that
    runs already may use what is left.
    A turn is otherwise the one of SV-017 itself, so nothing that the adapter tells it is lost.
"""

from asyncio import TaskGroup
from collections.abc import Iterable

from addon.speech.trial import MeteredRecognizer, MeteredSynthesizer, Trial
from addon.v1.providers import Chosen
from mikrobi.dialogue.turn.ports import Audio, Voice, Wire
from mikrobi.dialogue.turn.turn import Dialogue, Turn
from mikrobi.identity.principals import Scope
from mikrobi.media.endpoint.decide import Endpointer, Window
from mikrobi.providers.asr.phrases import rank
from mikrobi.providers.asr.turn import Recognition
from mikrobi.providers.tts.ports import SpeechError
from mikrobi.providers.tts.text import Segment, Segmenter
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.resume.records import Context


class Refused:
    """The turn of a device whose trial is over. It fails with the cancel(timeout) of its start."""

    async def __call__(self, fence: Fence, /) -> str:
        raise RuntimeError("the trial is over")

    def hear(self, audio: Audio) -> None:
        pass

    def stop(self, audio: Audio | None = None, windows: Iterable[Window] = ()) -> None:
        pass

    def drained(self) -> None:
        pass


class Budgeted:
    """A Dialogue that starts no turn beyond the trial."""

    def __init__(self, talk: Dialogue[Segment], trial: Trial) -> None:
        self._talk = talk
        self._trial = trial

    @property
    def conversation(self) -> int:
        return self._talk.conversation

    def listen(self, wire: Wire, *, manual: bool) -> Turn[Segment] | Refused:
        return self._talk.listen(wire, manual=manual) if self._charged() else Refused()

    def greet(self, wire: Wire) -> Turn[Segment] | Refused:
        return self._talk.greet(wire) if self._charged() else Refused()

    def _charged(self) -> bool:
        if self._trial.over:
            return False
        self._trial.start_turn()
        return True


def _recall(talk: Dialogue[Segment], context: Context) -> None:
    """A resumed conversation goes on with what the older session really said."""
    for exchange in context:
        spoken = talk.history.open(exchange.heard)
        spoken.say(0, exchange.spoken, True)
        spoken.close()
    if context:
        # Nobody knows here when it was active last. Without a time it would never end.
        talk.active(talk.clock.now)


def open_talk(
    session: Session, clock: Clock, jobs: TaskGroup, scope: Scope, chosen: Chosen, context: Context
) -> Dialogue[Segment] | Budgeted:
    """Pre: `scope` is that of the session's admission. `jobs` outlives the session."""
    providers, trial = chosen.providers, chosen.trial
    phrases = rank(scope, providers.phrases)

    def recognize(session: Session, fence: Fence) -> Recognition:
        recognizer = providers.recognizer(session, clock, fence)
        if trial is not None:
            recognizer = MeteredRecognizer(recognizer, trial)
        return Recognition(session, clock, fence, recognizer, phrases)

    synthesizer = providers.synthesizer
    if trial is not None:
        synthesizer = MeteredSynthesizer(synthesizer, trial)
    talk = Dialogue(
        session,
        clock,
        jobs,
        scope,
        providers.gateway,
        Voice(Segmenter, synthesizer, SpeechError),
        recognize,
        lambda manual: Endpointer(providers.policy, manual=manual),
    )
    _recall(talk, context)
    return talk if trial is None else Budgeted(talk, trial)
