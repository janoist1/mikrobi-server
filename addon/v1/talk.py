"""The dialogue of one connection: SV-017 on the providers of the process, inside its trial.

    talk = open_talk(session, clock, jobs, scope, chosen, owner, recall)
    Adapter(..., talk, ...)                    # it starts what listen() and greet() return

As addon/speech/path.py. Its Speech starts its turns itself, and here the adapter does.

Invariants
    A turn is charged before it asks a provider. Audio and text are charged on their way to one.
    Once the trial is closed a new turn ends with cancel(timeout) and asks nobody, or it says the
    notice of the trial and nothing else. A turn that runs already may use what is left.
    Before that the trial may refuse the model alone (SV-077). Then a turn listens as always, and
    says the notice only where it would have asked the model.
    A turn is otherwise the one of SV-017 itself, so nothing that the adapter tells it is lost.
"""

from asyncio import TaskGroup
from collections.abc import Callable, Iterable
from datetime import datetime
from itertools import takewhile

from addon.speech.trial import Allowance, MeteredRecognizer, MeteredSynthesizer
from addon.v1.hints import HINTS
from addon.v1.notice import Notice
from addon.v1.providers import Chosen
from mikrobi.dialogue.prompt.today import today
from mikrobi.dialogue.turn.history import Recall
from mikrobi.dialogue.turn.plan import Modes
from mikrobi.dialogue.turn.ports import Audio, Command, Look, Voice, Wire
from mikrobi.dialogue.turn.turn import Dialogue, Turn
from mikrobi.identity.principals import Scope
from mikrobi.language import pack
from mikrobi.media.endpoint.decide import Endpointer, Window
from mikrobi.memory.context.commands import commands
from mikrobi.memory.context.family import Context
from mikrobi.providers.asr.phrases import Source, rank
from mikrobi.providers.asr.turn import Recognition
from mikrobi.providers.tts.ports import SpeechError
from mikrobi.providers.tts.text import Segment, Segmenter
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.resume.ownership import Owner
from mikrobi.storage.store import Place
from mikrobi.tools.home.control import Hand

type Exchanges = tuple[tuple[str, str], ...]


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

    def __init__(self, talk: Dialogue[Segment], trial: Allowance) -> None:
        self._talk = talk
        self._trial = trial
        talk.refusal = lambda: None if trial.may_ask else trial.refused() or ""

    @property
    def conversation(self) -> int:
        return self._talk.conversation

    def forget(self) -> None:
        self._talk.forget()

    def listen(self, wire: Wire, *, manual: bool, called: int = 0) -> Turn[Segment] | Refused:
        if self._charged():
            return self._talk.listen(wire, manual=manual, called=called)
        words = self._trial.notice()
        return Refused() if words is None else Notice.of_upload(self._talk, wire, words, manual)

    def greet(self, wire: Wire) -> Turn[Segment] | Refused:
        if self._charged():
            return self._talk.greet(wire)
        words = self._trial.notice()
        return Refused() if words is None else Notice(self._talk, wire, None, words)

    def _charged(self) -> bool:
        if self._trial.closed:
            return False
        self._trial.start_turn()
        return True


def _before(earlier: Exchanges, resumed: Exchanges) -> Exchanges:
    """What was said before `resumed`. Every conversation may begin with the same words."""
    size = len(resumed)
    for start in range(len(earlier) - size, -1, -1):
        if earlier[start : start + size] == resumed:
            return earlier[:start]
    # The store keeps less than was resumed, or an answer went on after the device was gone.
    return tuple(takewhile(lambda exchange: exchange not in resumed, earlier))


def _recall(talk: Dialogue[Segment], owner: Owner) -> None:
    """A resumed conversation goes on with what the older session really said, at its true age.

    So the next voice may find that it is over, however often the device has reconnected.
    """
    # An order to the memory is an empty exchange (memory.py).
    resumed = tuple((e.heard, e.spoken) for e in owner.context if e.heard)
    if resumed:
        # The store has them too, and what the device did not see the end of (RES-3).
        talk.history.earlier = _before(talk.history.earlier, resumed)
    for exchange in owner.context:
        spoken = talk.history.open(exchange.heard)
        if exchange.own:
            spoken.say(0, exchange.own, True)
        if exchange.beside:
            spoken.beside(whole=not exchange.own)
            spoken.say(0, exchange.spoken[-exchange.beside :].lstrip(), True)
        spoken.close()
    if owner.context:
        talk.active(talk.clock.now - owner.idle_us)
    else:
        talk.modes.end()  # What an older session agreed on belongs to a conversation that is over.
    owner.follow(lambda: talk.activity)


def open_talk(
    session: Session,
    clock: Clock,
    jobs: TaskGroup,
    scope: Scope,
    chosen: Chosen,
    owner: Owner,
    recall: Recall = tuple,
    persona: str = pack.prompt.PERSONA,
    modes: Modes | None = None,
    family: Context | None = None,
    hand: Hand | None = None,
    own: Recall = tuple,
    robot: Command = lambda _: None,
    now: Callable[[], datetime] | None = None,
    look: Look = lambda _: None,
) -> Dialogue[Segment] | Budgeted:
    """Pre: `scope` is that of the session's admission and `owner`. `jobs` outlives the session.

    `recall` tells what was said in this scope before the conversation.
    `own` tells the same without what is about a device.
    `modes` are those of this robot, which a resumed conversation keeps.
    `family` is what its household asked to remember.
    `hand` is that of this scope on the devices of its household, if it has any.
    `robot` takes the spoken orders about the robot itself.
    `now` is the time where the household lives. Without it the model is told none.
    `look` looks up what a question needs, such as the weather.
    """
    providers, trial = chosen.providers, chosen.trial
    devices = (Source(0, hand.phrases, scope),) if hand else ()
    phrases = rank(scope, (HINTS, *providers.phrases, *devices))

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
        lambda manual, now: Endpointer(providers.policy, manual=manual, moment=now),
        recall,
        persona,
        modes,
        hand,
    )
    talk.history.own = own
    talk.command = robot
    talk.look = look
    if now is not None:
        talk.today = lambda question: today(now(), question)
    if family is not None:
        place = Place.of(scope)

        def forgot() -> None:
            talk.forget()
            owner.forget()

        talk.history.about = lambda room: family.block(place, room)
        memory = commands(family, forgot)
        talk.command = lambda text: memory(text) or robot(text)
    _recall(talk, owner)
    return talk if trial is None else Budgeted(talk, trial)
