"""The turn owner. The package contract states the rules."""

from asyncio import Task, TaskGroup
from collections.abc import Callable, Iterable

from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.capture import Capture, microseconds
from mikrobi.dialogue.turn.history import History, Spoken, json_bytes
from mikrobi.dialogue.turn.intent import Intent, classify
from mikrobi.dialogue.turn.ports import (
    Audio,
    Cancel,
    Close,
    Gateway,
    GatewayError,
    Listener,
    Next,
    Outcome,
    Recognize,
    Role,
    Segment,
    Voice,
    Window,
    Wire,
)
from mikrobi.dialogue.turn.speech import Patience, Refused, Script, Signal, Speaker
from mikrobi.identity.principals import Scope
from mikrobi.media.endpoint.decide import Reason
from mikrobi.media.endpoint.hungarian import words
from mikrobi.sessions.core.ports import Clock, Fence, wait_until
from mikrobi.sessions.core.session import Session

STALL_US = 2_000_000
FILLER_US = 2_500_000
FIRST_AUDIO_US = 30_000_000
# What the gateway's request cap leaves for the question and the history, in
# bytes of JSON, after the persona, the model name and the envelope.
TEXT_BYTES = 4_608

CALLED = ("Igen?", "Hallgatlak!", "Mondd csak!")
FAREWELLS = ("Rendben, szia!", "Jó, akkor pihenek.", "Szia, majd szólj!")
FILLERS = (
    "Hadd gondolkozzam egy kicsit.",
    "Egy kis türelmet kérek.",
    "Hm, ezen gondolkodnom kell.",
)
APOLOGIES = ("Ne haragudj, most nem tudok válaszolni.", "Bocsánat, ez most nem sikerült.")


class Dialogue[S: Segment]:
    """One conversation on one session. It holds nothing about a running turn."""

    def __init__(
        self,
        session: Session,
        clock: Clock,
        jobs: TaskGroup,
        scope: Scope,
        gateway: Gateway,
        voice: Voice[S],
        recognize: Recognize,
        listener: Callable[[bool], Listener],
    ) -> None:
        """`listener` makes the endpoint decision of one upload. True means manual."""
        self.session = session
        self.clock = clock
        self.jobs = jobs
        self.scope = scope
        self.gateway = gateway
        self.voice = voice
        self.recognize = recognize
        self.listener = listener
        self.history = History()
        self.quiet_at: int | None = None
        self.was_empty = False
        self._used: dict[tuple[str, ...], int] = {}

    def listen(self, wire: Wire, *, manual: bool) -> "Turn[S]":
        return Turn(self, wire, Capture(self.clock, self.listener(manual), manual=manual))

    def greet(self, wire: Wire) -> "Turn[S]":
        return Turn(self, wire, None)

    def phrase(self, choices: tuple[str, ...]) -> str:
        """Take turns, so that nothing is said twice in a row."""
        used = self._used.get(choices, 0)
        self._used[choices] = used + 1
        return choices[used % len(choices)]


class Turn[S: Segment]:
    """TurnWork, once. hear() and stop() are effects for Session.post with its fence."""

    def __init__(self, talk: Dialogue[S], wire: Wire, capture: Capture | None) -> None:
        self._talk = talk
        self._session = talk.session
        self._clock = talk.clock
        self._wire = wire
        self._capture = capture
        self._signal = Signal()
        self._timers: list[Task[None]] = []
        self._hurried = False
        self._audible = False

    def hear(self, audio: Audio) -> None:
        end = self._upload.hear(audio)
        if end is None:
            return
        # In this very step, so that no later packet counts as accepted.
        if end.reason is not Reason.GAP:
            limit = end.reason is Reason.LIMIT
            self._wire.close_upload(Close.TIMEOUT if limit else Close.ENDPOINT)
        self._signal.notify()

    def stop(self, audio: Audio | None = None, windows: Iterable[Window] = ()) -> None:
        self._upload.stop(audio, windows)
        self._signal.notify()

    @property
    def _upload(self) -> Capture:
        if self._capture is None:
            raise RuntimeError("no upload in this turn")
        return self._capture

    async def __call__(self, fence: Fence, /) -> str:
        self._fence = fence
        self._timeout = self._wire.cancel(Cancel.TIMEOUT)
        self._speaker = Speaker(self._session, self._clock, fence, self._talk.voice, self._signal)
        try:
            if self._capture is None:
                self._limit_silence()
                return await self._canned(Role.GREETING, CALLED, Next.LISTEN)
            return await self._converse(self._capture)
        finally:
            for timer in self._timers:
                timer.cancel()

    # Capture and recognition

    async def _converse(self, capture: Capture) -> str:
        talk = self._talk
        recognition = talk.recognize(self._session, self._fence)
        capture.connect(recognition)
        self._timers.append(talk.jobs.create_task(self._watch(capture, self._clock.now)))
        await self._signal.until(lambda: capture.end is not None)
        self._limit_silence()
        hurry = self._clock.now + FILLER_US
        end = capture.end
        assert end is not None
        if end.reason is Reason.GAP:
            self._session.cancel(self._fence, self._wire.cancel(Cancel.MEDIA_GAP))
            raise RuntimeError("missing upload")
        self._session.mark(self._fence, "server_endpoint_decided", sample=end.speech_end)
        since = None
        if talk.quiet_at is not None and capture.voiced_at is not None:
            since = capture.voiced_at - talk.quiet_at
        result = await recognition.finish(
            voiced_us=microseconds(capture.voiced_samples), since_reply_us=since
        )
        text = result.text.strip()
        if not words(text):
            again = capture.speech and not capture.manual and not talk.was_empty
            talk.was_empty = again
            return self._wire.turn_end(Outcome.EMPTY, Next.LISTEN if again else Next.IDLE)
        talk.was_empty = False
        self._wire.transcript(text)
        following = Next.IDLE if capture.manual else Next.LISTEN
        intent = classify(text, first=not talk.history.started)
        if intent is Intent.CALL:
            return await self._canned(Role.ANSWER, CALLED, following)
        if intent is Intent.FAREWELL:
            talk.history.clear()
            return await self._canned(Role.ANSWER, FAREWELLS, Next.SLEEP)
        return await self._answer(text, hurry, following)

    async def _watch(self, capture: Capture, opened: int) -> None:
        """Silence is only what the device sent. A network that falls behind is a failure."""
        while capture.end is None and self._session.live(self._fence):
            due = opened + microseconds(capture.samples) + STALL_US
            if self._clock.now >= due:
                self._expire()
            else:
                await wait_until(self._clock, due)

    # Replies

    async def _canned(self, kind: Role, choices: tuple[str, ...], following: Next) -> str:
        self._wire.reply_begin(kind)
        spoken = await self._say(kind, choices)
        return self._wire.turn_end(Outcome.OK if spoken else Outcome.FAILED, following)

    async def _answer(self, question: str, hurry: int, following: Next) -> str:
        talk = self._talk
        room = TEXT_BYTES - json_bytes(question)
        prompt = Prompt(talk.scope, self._fence, question, talk.history.context(room))
        self._wire.reply_begin(Role.ANSWER)
        spoken = talk.history.open(question)
        answer = self._script(spoken=spoken)

        async def think(fence: Fence) -> None:
            await self._think(fence, prompt, answer)

        self._session.spawn(self._fence, think)
        self._at(hurry, self._hurry)
        await self._signal.until(lambda: answer.begun or answer.complete or self._hurried)
        if not (answer.begun or answer.complete):
            await self._say(Role.FILLER, FILLERS)
        if not await answer.start():
            await self._say(Role.ANSWER, APOLOGIES)
            return self._wire.turn_end(Outcome.FAILED, Next.IDLE)
        spoken.progress(await self._play(Role.ANSWER, answer, spoken.progress))
        return self._wire.turn_end(Outcome.OK, following)

    async def _think(self, fence: Fence, prompt: Prompt, answer: Script[S]) -> None:
        segmenter = self._talk.voice.segmenter()

        def emit(owner: Fence, text: str) -> bool:
            if not self._session.live(owner):
                return False
            for segment in segmenter.feed(text):
                answer.add(segment)
            return True

        patience = Patience(self._clock)
        asking = True
        while asking:
            try:
                await self._talk.gateway.stream(self._session, fence, prompt, emit)
                asking = False
            except GatewayError:
                # After a failure the turn is fenced, and this wait is already cancelled.
                asking = await patience.again()
        for segment in segmenter.finish():
            answer.add(segment)
        answer.finish()

    async def _say(self, role: Role, choices: tuple[str, ...]) -> bool:
        """One of our own phrases. False means that nobody heard it."""
        script = self._script(filler=role is Role.FILLER)
        for segment in self._talk.voice.segments(self._talk.phrase(choices)):
            script.add(segment)
        script.finish()
        try:
            audible = await script.start()
        except Refused:
            return False
        return audible and await self._play(role, script, lambda _: None) > 0

    def _script(self, *, filler: bool = False, spoken: Spoken | None = None) -> Script[S]:
        return Script(self._speaker, self._wire, self._signal, filler=filler, spoken=spoken)

    async def _play(self, role: Role, script: Script[S], progress: Callable[[int], None]) -> int:
        self._audible = self._audible or role is not Role.FILLER
        try:
            return await self._wire.play(role, script, progress)
        finally:
            self._talk.quiet_at = self._clock.now  # Also when a cancel cut it off.

    # Timers. They run outside the turn, so that a cancelled turn never joins one.

    def _at(self, due: int, effect: Callable[[], None]) -> None:
        async def run() -> None:
            await wait_until(self._clock, due)
            if self._session.live(self._fence):
                effect()

        self._timers.append(self._talk.jobs.create_task(run()))

    def _hurry(self) -> None:
        self._hurried = True
        self._signal.notify()

    def _limit_silence(self) -> None:
        self._at(self._clock.now + FIRST_AUDIO_US, self._expire_silence)

    def _expire_silence(self) -> None:
        if not self._audible:
            self._expire()

    def _expire(self) -> None:
        self._session.trace.increment("timeouts")
        self._session.cancel(self._fence, self._timeout)
