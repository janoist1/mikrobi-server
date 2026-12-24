"""SV-018 speech path interface 2. One composition of the whole path per device session.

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
    `trial` is one object for every session of the trial, also after a reconnect. It
    bounds the turns, the length, the recognized audio and the synthesized text. The
    admission's quotas bound the model usage, with at most one request per turn.

Invariants
    No tool exists here, so the model is offered none and no effect can start. addon/v1 has them.
    A session shares nothing with another one but the trial and the Providers, which
    are service owned and keep the limits of their own contracts.
    A turn is charged before it asks a provider. Once the trial is over, listen and
    greet still take the turn number, but the turn ends inside the call: its fence is
    dead, the device gets cancel(timeout) and no packet of it is decoded. A turn that
    already runs may finish after the length, but never exceeds another limit.
    The trace declares the stages that apply as the turn reaches them: the upload at
    the start, the model when it is asked, the output when a reply begins. So a
    direct answer has no model stage and an empty turn no output stage.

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

from addon.speech.trial import MeteredRecognizer, MeteredSynthesizer
from addon.speech.trial import Trial as Trial
from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Cancel, Functions, Gateway, ToolCall, Voice, Wire
from mikrobi.dialogue.turn.turn import Dialogue, Turn
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.media.endpoint.decide import DEFAULT_POLICY, Endpointer, Policy
from mikrobi.media.input.stream import InputStream
from mikrobi.media.input.vad import EnergyVad, Vad
from mikrobi.metrics.trace import SPEECH
from mikrobi.providers.asr.phrases import Source, rank
from mikrobi.providers.asr.ports import Recognizer
from mikrobi.providers.asr.turn import Recognition
from mikrobi.providers.tts.ports import PLAIN, SpeechError, Synthesizer
from mikrobi.providers.tts.ports import Speech as Spoken
from mikrobi.providers.tts.text import Segment, Segmenter, Style
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

UPLOAD = SPEECH[: SPEECH.index("server_reply_dispatched")]
MODEL = SPEECH[len(UPLOAD) : SPEECH.index("server_synthesis_requested")]
OUTPUT = SPEECH[len(UPLOAD) + len(MODEL) :]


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


class _Gateway:
    """Declares the stages of a generated reply."""

    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway

    async def stream(
        self,
        session: Session,
        fence: Fence,
        prompt: Prompt,
        emit: Callable[[Fence, str], bool],
        functions: Functions = (),
    ) -> tuple[ToolCall, ...]:
        session.trace.expect((*MODEL, *OUTPUT))
        return await self._gateway.stream(session, fence, prompt, emit, functions)


class _Synthesizer:
    """Declares the stages of a direct reply. A filler comes only after the model was asked."""

    def __init__(self, synthesizer: Synthesizer) -> None:
        self._synthesizer = synthesizer

    def speak(
        self,
        session: Session,
        fence: Fence,
        segment: Segment,
        style: Style = PLAIN,
        *,
        filler: bool = False,
    ) -> Spoken:
        session.trace.expect(OUTPUT)
        return self._synthesizer.speak(session, fence, segment, style, filler=filler)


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

        def recognize(session: Session, fence: Fence) -> Recognition:
            recognizer = MeteredRecognizer(providers.recognizer(session, clock, fence), trial)
            return Recognition(session, clock, fence, recognizer, phrases)

        metered = MeteredSynthesizer(providers.synthesizer, trial)
        self._session = session
        self._vad = providers.vad
        self._trial = trial
        self._talk = Dialogue(
            session,
            clock,
            jobs,
            principal.scope,
            _Gateway(providers.gateway),
            Voice(Segmenter, _Synthesizer(metered), SpeechError),
            recognize,
            lambda manual, now: Endpointer(providers.policy, manual=manual, moment=now),
        )

    @property
    def over(self) -> bool:
        """The trial admits no further turn, on any session."""
        return self._trial.over

    def new_input(self, frame_ms: int, max_payload: int) -> InputStream:
        """The decoder and detector of one upload."""
        return InputStream(frame_ms, max_payload, vad_factory=self._vad)

    def listen(self, number: int, wire: Wire, *, manual: bool) -> Live:
        return self._start(number, wire, self._talk.listen(wire, manual=manual), UPLOAD)

    def greet(self, number: int, wire: Wire) -> Live:
        return self._start(number, wire, self._talk.greet(wire), OUTPUT)

    def _start(
        self, number: int, wire: Wire, turn: Turn[Segment], applicable: Iterable[str]
    ) -> Live:
        failure = wire.cancel(Cancel.TIMEOUT)
        refused = self.over
        stages = () if refused else applicable
        fence = self._session.start(number, turn, failure, applicable=stages)
        # Nothing of the turn has run yet, and after a cancel nothing of it will.
        if refused:
            self._session.cancel(fence, failure)
        else:
            self._trial.start_turn()
        return Live(fence, turn)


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
