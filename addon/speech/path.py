"""SV-018 speech path interface 1. One composition of the whole path per device session.

    async with open_speech(session, clock, providers, trial) as speech:
        streams = Streams(..., new_input=speech.new_input)      # SV-020, one per socket
        live = speech.listen(number, wire, manual=False)        # a listen_open
        live = speech.greet(number, wire)                       # a wake_event(greeting=true)

This is the one place where an adapter plugs in. SV-063 hands over the Wire of SV-021.

    packet -> InputStream(VAD) -> Turn.hear -> Recognition + Endpointer
           -> Dialogue -> Gateway -> Segmenter -> Synthesizer -> Wire.play -> OutputStream

Preconditions
    `session` is new and admitted for a device. open_speech opens and closes it.
    The adapter gives `live.fence` to its Wire before it awaits anything, and calls
    `live.turn` as the SV-017 contract says. Its play() runs one OutputStream.
    It marks server_packet_received and server_first_usable_pcm(sample=0), which
    happen before this path sees the audio.
    The admission's quotas bound the model usage. `trial` bounds everything else.

Invariants
    No tool exists here, so the model is offered none and no effect can start.
    A session shares nothing with another one but the Providers, which are service
    owned and keep the limits of their own contracts.
    A trial admits at most `turns` turns, and none from `length_us` on after the
    opening. The turn after that is announced to the device as cancel(timeout)
    before any provider work. A turn that already runs may finish.

Postconditions
    A turn ends as the SV-017 contract lists, so a provider that stalls ends it with
    cancel(timeout) and one count in `timeouts`. The next turn may start at once.
    At the exit every turn and timer has ended. An error of the body, such as the
    EOFError of a lost socket, leaves unchanged and not as an ExceptionGroup.
"""

from asyncio import TaskGroup
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mikrobi.dialogue.turn.ports import Cancel, Gateway, Voice, Wire
from mikrobi.dialogue.turn.turn import Dialogue, Turn
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.media.endpoint.decide import DEFAULT_POLICY, Endpointer, Policy
from mikrobi.media.input.stream import InputStream
from mikrobi.media.input.vad import EnergyVad, Vad
from mikrobi.metrics.trace import SPEECH
from mikrobi.providers.asr.phrases import Source, rank
from mikrobi.providers.asr.ports import Recognizer
from mikrobi.providers.asr.turn import Recognition
from mikrobi.providers.tts.ports import SpeechError, Synthesizer
from mikrobi.providers.tts.text import Segment, Segmenter
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

# A greeting has no upload, recognition or model text to segment. metrics-v1.0 omits those.
GREETING = SPEECH[SPEECH.index("server_synthesis_requested") :]


class TrialOver(Exception):
    """The turn was refused. Nothing of it reached a provider."""


@dataclass(frozen=True, slots=True)
class Trial:
    """No defaults, so that nobody runs providers without having chosen a limit."""

    turns: int
    length_us: int

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 1 for value in (self.turns, self.length_us)):
            raise ValueError("a trial needs positive limits")


@dataclass(frozen=True, slots=True, repr=False)
class Providers:
    """Everything that a double replaces. `recognizer` makes a fresh one for each upload."""

    recognizer: Callable[[Session, Clock, Fence], Recognizer]
    gateway: Gateway
    synthesizer: Synthesizer
    phrases: tuple[Source, ...] = ()
    vad: Callable[[], Vad] = EnergyVad
    policy: Policy = DEFAULT_POLICY


@dataclass(frozen=True, slots=True)
class Live:
    fence: Fence
    turn: Turn[Segment]


class Speech:
    """Made by open_speech."""

    def __init__(
        self, session: Session, clock: Clock, jobs: TaskGroup, providers: Providers, trial: Trial
    ) -> None:
        # As in SV-012 and SV-014: the identity comes from the session, never from an argument.
        principal = session._admission.principal
        if isinstance(principal, DemoPrincipal):
            raise ValueError("the speech path needs a device")
        phrases = rank(principal.scope, providers.phrases)
        self._session = session
        self._clock = clock
        self._vad = providers.vad
        self._turns_left = trial.turns
        self._until = clock.now + trial.length_us
        self._talk = Dialogue(
            session,
            clock,
            jobs,
            principal.scope,
            providers.gateway,
            Voice(Segmenter, providers.synthesizer, SpeechError),
            lambda session, fence: Recognition(
                session, clock, fence, providers.recognizer(session, clock, fence), phrases
            ),
            lambda manual: Endpointer(providers.policy, manual=manual),
        )

    @property
    def over(self) -> bool:
        """No further turn will be admitted."""
        return self._turns_left < 1 or self._clock.now >= self._until

    def new_input(self, frame_ms: int, max_payload: int) -> InputStream:
        """The decoder and detector of one upload."""
        return InputStream(frame_ms, max_payload, vad_factory=self._vad)

    def listen(self, number: int, wire: Wire, *, manual: bool) -> Live:
        return self._start(number, wire, self._talk.listen(wire, manual=manual), SPEECH)

    def greet(self, number: int, wire: Wire) -> Live:
        return self._start(number, wire, self._talk.greet(wire), GREETING)

    def _start(
        self, number: int, wire: Wire, turn: Turn[Segment], applicable: Iterable[str]
    ) -> Live:
        work = _refuse if self.over else turn
        failure = wire.cancel(Cancel.TIMEOUT)
        fence = self._session.start(number, work, failure, applicable=applicable)
        self._turns_left -= 1
        return Live(fence, turn)


async def _refuse(fence: Fence, /) -> str:
    """The session announces a failed turn to the device."""
    raise TrialOver


@asynccontextmanager
async def open_speech(
    session: Session, clock: Clock, providers: Providers, trial: Trial
) -> AsyncIterator[Speech]:
    failure: Exception | None = None
    # The turns' timers live here, so that they outlive the session.
    async with TaskGroup() as jobs:
        try:
            speech = Speech(session, clock, jobs, providers, trial)
            async with session.open():
                yield speech
        except Exception as error:
            failure = error
    if failure is not None:
        raise failure
