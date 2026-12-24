"""The turn owner. The package contract states the rules."""

from asyncio import Task, TaskGroup
from collections.abc import AsyncIterator, Callable, Iterable

from mikrobi.dialogue.game.tags import Tags
from mikrobi.dialogue.prompt import Prompt, json_bytes
from mikrobi.dialogue.story.tempo import only_tempo
from mikrobi.dialogue.turn.again import asks_again, slower
from mikrobi.dialogue.turn.capture import RATE, Capture, microseconds
from mikrobi.dialogue.turn.history import Activity, History, Recall, Spoken
from mikrobi.dialogue.turn.intent import Intent, classify
from mikrobi.dialogue.turn.moment import moment
from mikrobi.dialogue.turn.plan import Modes, Plan
from mikrobi.dialogue.turn.ports import (
    Audio,
    Cancel,
    Close,
    Command,
    Functions,
    Gateway,
    GatewayError,
    GoOn,
    Listener,
    Look,
    Next,
    Outcome,
    Recognize,
    Role,
    Segment,
    ToolCall,
    Tools,
    Voice,
    Wire,
)
from mikrobi.dialogue.turn.speech import Filler, Patience, Refused, Script, Signal, Speaker
from mikrobi.identity.principals import Scope
from mikrobi.language import pack
from mikrobi.language.text import words
from mikrobi.media.endpoint.decide import Reason, Window
from mikrobi.media.endpoint.policy import Moment
from mikrobi.sessions.core.ports import Clock, Fence, wait_until
from mikrobi.sessions.core.session import Session

STALL_US = 2_000_000
FILLER_US = 2_500_000
FIRST_AUDIO_US = 30_000_000
# Once the reply plays: the longest wait for its next PCM, and the whole reply.
# SV-015 needs up to 8 s to open a segment, after up to 1 s of refusals.
PAUSE_US = 10_000_000
REPLY_US = 600_000_000  # PROTOCOL.md allows 10 min per story stream.
# Without a voice or a reply for this long the conversation is over. The fork
# closed its connection then (close_connection_no_voice_time).
CONVERSATION_US = 120_000_000
# What the gateway's request cap leaves for the question and the history, in
# bytes of JSON with the note, after the longest persona, the rules, the model name and the envelope.
TEXT_BYTES = 4_608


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
        listener: Callable[[bool, Moment], Listener],
        recall: Recall = tuple,
        persona: str = pack.prompt.PERSONA,
        modes: Modes | None = None,
        tools: Tools | None = None,
    ) -> None:
        """`listener` makes the endpoint decision of one upload. True means manual.
        The Moment tells how long to wait (moment.py).

        `recall` tells what was said before, at the start of each conversation.
        `modes` has what a conversation agreed on that began on an older session.
        `tools` are offered to the model with each question.
        """
        self.session = session
        self.clock = clock
        self.jobs = jobs
        self.scope = scope
        self.gateway = gateway
        self.voice = voice
        self.recognize = recognize
        self.listener = listener
        self.history = History(recall)
        self.persona = persona
        self.modes = modes or Modes()
        self.tools = tools
        self.command: Command = lambda _: None
        self.today: Callable[[str], str] = lambda question: ""
        """The date and the time, for the answer to this question."""
        self.look: Look = lambda _: None
        self.refusal: Callable[[], str | None] = lambda: None
        """Asked where a turn needs the model. None if it may ask it. Otherwise what to say
        instead, and with nothing to say the turn fails."""
        self.quiet_at: int | None = None
        self.conversation = 0
        """Grows with each end. Text from before belongs to no later conversation."""
        self.wordless = 0
        """Samples of the uploads in a row that had sound but no words."""
        self.activity = Activity(clock)
        """Of the present conversation. Each end puts a new one in its place."""
        self._used: dict[tuple[str, ...], int] = {}

    def listen(self, wire: Wire, *, manual: bool, called: int = 0) -> "Turn[S]":
        """`called` samples of the upload are from before a wake phrase was recognized."""
        now = moment(self.modes, self.history)
        no_speech = now.first_word_ms * RATE // 1000
        capture = Capture(
            self.clock,
            self.listener(manual, now),
            manual=manual,
            called=called,
            no_speech=no_speech,
        )
        return Turn(self, wire, capture)

    def greet(self, wire: Wire) -> "Turn[S]":
        return Turn(self, wire, None)

    def resume(self, now: int) -> None:
        """Somebody speaks or wakes the robot. Forget a conversation that is over."""
        at = self.activity.at
        if at is not None and now - at >= CONVERSATION_US:
            self.end()

    def forget(self) -> None:
        """Drop all text of the conversation, also what a reconnect would bring back.

        What it has agreed on goes on: an open riddle, its tempo and its age.
        """
        self.history.clear()
        self.modes.latest.clear()
        self.conversation += 1

    def end(self) -> None:
        self.forget()
        self.modes.end()
        self.drop_question()
        self.wordless = 0
        self.activity = Activity(self.clock, self.activity.at)

    def drop_question(self) -> None:
        """No later word answers what a tool has asked back."""
        if self.tools is not None:
            self.tools.forget()

    def voiced(self, capture: Capture) -> None:
        """At each input, so that the voice counts however the turn ends."""
        if capture.voiced_at is not None and capture.last_voiced_at is not None:
            self.resume(capture.voiced_at)
            self.active(capture.last_voiced_at)

    def active(self, at: int) -> None:
        """`at` is negative for what an older session heard before this clock began."""
        last = self.activity.at
        self.activity.at = at if last is None else max(last, at)

    def phrase(self, choices: tuple[str, ...]) -> str:
        """Take turns, so that nothing is said twice in a row."""
        if len(choices) == 1:
            return choices[0]  # The answer to a command. It must not stay here.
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
        self._leaving = False  # The farewell is being said.
        self._aside = False  # The reply is about a tool only, so it is no part of a game.
        self._filler: Filler[S] | None = None

    def hear(self, audio: Audio) -> None:
        end = self._upload.hear(audio)
        self._talk.voiced(self._upload)
        if end is None:
            return
        # In this very step, so that no later packet counts as accepted.
        if end.reason is not Reason.GAP:
            limit = end.reason is Reason.LIMIT
            self._wire.close_upload(Close.TIMEOUT if limit else Close.ENDPOINT)
        self._signal.notify()

    def stop(self, audio: Audio | None = None, windows: Iterable[Window] = ()) -> None:
        self._upload.stop(audio, windows)
        self._talk.voiced(self._upload)
        self._signal.notify()

    def drained(self) -> None:
        """The device has confirmed the end of a reply stream. A farewell is then over."""
        if self._leaving:
            self._leaving = False
            self._talk.end()

    @property
    def _upload(self) -> Capture:
        if self._capture is None:
            raise RuntimeError("no upload in this turn")
        return self._capture

    async def __call__(self, fence: Fence, /) -> str:
        self._fence = fence
        self._timeout = self._wire.cancel(Cancel.TIMEOUT)
        style = self._talk.modes.tempo.style(tale=False)
        self._speaker = Speaker(
            self._session, self._clock, fence, self._talk.voice, self._signal, style
        )
        try:
            if self._capture is None:
                self._talk.resume(self._clock.now)
                self._talk.wordless = 0
                self._limit_silence()
                return await self._canned(Role.GREETING, pack.replies.CALLED, Next.LISTEN)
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
        if not self._session.live(self._fence):
            raise RuntimeError("recognizer failed")
        talk.resume(self._clock.now if capture.voiced_at is None else capture.voiced_at)
        text = result.text.strip()
        if not words(text):
            return self._wire.turn_end(Outcome.EMPTY, self._after_empty(capture))
        talk.wordless = 0
        thinks = pack.pauses.only_thinks(text)
        if thinks and not capture.manual:
            return self._wire.turn_end(Outcome.EMPTY, Next.LISTEN)
        self._wire.transcript(text)
        if thinks and talk.modes.game.running:
            self._wire.answers("")
            return await self._phrase(Role.ANSWER, pack.replies.THINK, Next.IDLE)
        following = Next.IDLE if capture.manual else Next.LISTEN
        intent = classify(text, first=not talk.history.started)
        if intent is Intent.CALL:
            return await self._canned(Role.ANSWER, pack.replies.CALLED, following)
        if intent is Intent.FAREWELL and not talk.modes.takes(text):
            self._leaving = True
            frame = await self._canned(Role.ANSWER, pack.replies.FAREWELLS, Next.SLEEP)
            self.drained()  # Nobody else tells if there was nothing to play.
            return frame
        if intent is Intent.STOP and not talk.modes.takes(text):
            return await self._canned(Role.ANSWER, pack.replies.STOPPED, Next.IDLE)
        if (work := talk.command(text)) is not None:
            if not asks_again(text):  # Else it may be the question that is said again.
                talk.drop_question()
            answer = await work
            talk.history.started = True
            if not isinstance(answer, GoOn):
                return await self._canned(Role.ANSWER, (answer,), following, kept=True)
            if answer.question == pack.requests.AGAIN and talk.modes.again()[0]:
                return await self._again(text, following)
            if answer.question:
                plan = talk.modes.beside(answer.question, talk.history.exchanges())
                self._speaker.style = plan.style
                if plan.tale:  # It sounds at the new volume itself.
                    self._wire.answers(answer.question)
                    return await self._answer(
                        answer.question, plan, hurry, following, done=answer.answer
                    )
                if plan.say:
                    both = f"{answer.answer} {talk.phrase(plan.say)}"
                    return await self._canned(Role.ANSWER, (both,), following)
            return await self._canned(Role.ANSWER, (answer.answer,), following)
        if asks_again(text):
            talk.history.started = True
            return await self._again(text, following)
        # Our question was the latest thing said, so a yes or no is for it and not for a game.
        settled = talk.tools is not None and talk.tools.settles(text)
        if settled:
            plan = talk.modes.aside()
        else:
            plan = talk.modes.plan(text, talk.history.exchanges())
        self._speaker.style = plan.style
        if plan.say:
            # Who asks again after a change of the tempo means the answer before it.
            kept = not only_tempo(text)
            return await self._canned(Role.ANSWER, plan.say, following, kept=kept)
        return await self._answer(text, plan, hurry, following, settled=settled)

    def _after_empty(self, capture: Capture) -> Next:
        """Noise may not end the listening before the time that silence would get."""
        talk = self._talk
        used = talk.wordless + capture.samples
        again = talk.wordless == 0 or used < capture.no_speech
        if capture.manual or not capture.speech or not again:
            talk.wordless = 0
            return Next.IDLE
        talk.wordless = used
        return Next.LISTEN

    async def _watch(self, capture: Capture, opened: int) -> None:
        """Silence is only what the device sent. A network that falls behind is a failure."""
        while capture.end is None and self._session.live(self._fence):
            due = opened + microseconds(capture.samples) + STALL_US
            if self._clock.now >= due:
                self._expire()
            else:
                await wait_until(self._clock, due)

    # Replies

    async def _canned(
        self, kind: Role, choices: tuple[str, ...], following: Next, *, kept: bool = False
    ) -> str:
        self._talk.drop_question()
        return await self._phrase(kind, choices, following, kept=kept)

    async def _again(self, text: str, following: Next) -> str:
        """It leaves no trace: not in the history, the tale, the game or a question of a tool."""
        modes = self._talk.modes
        said, tale = modes.again()
        if not said:
            self._talk.drop_question()
        self._wire.answers("")
        self._speaker.style = modes.tempo.style(tale=tale, slower=slower(text))
        return await self._phrase(Role.ANSWER, (said,) if said else pack.replies.NOTHING, following)

    async def _phrase(
        self, kind: Role, choices: tuple[str, ...], following: Next, *, kept: bool = False
    ) -> str:
        self._wire.reply_begin(kind)
        spoken = await self._say(kind, choices, kept=kept)
        return self._wire.turn_end(Outcome.OK if spoken else Outcome.FAILED, following)

    async def _answer(
        self,
        question: str,
        plan: Plan,
        hurry: int,
        following: Next,
        *,
        settled: bool = False,
        done: str = "",
    ) -> str:
        """`done` tells what a command has done before. It is said only if there is no answer."""
        talk, kind = self._talk, Role.STORY if plan.tale else Role.ANSWER
        if not settled and (refusal := talk.refusal()) is not None:
            return await self._refuse(plan, f"{done} {refusal}".strip())
        if plan.tale:
            talk.modes.game.end()
        self._wire.reply_begin(kind)
        spoken = talk.history.open(question)
        talk.modes.latest.open(spoken, tale=plan.tale)
        answer, tags = self._script(spoken), Tags()

        async def think(fence: Fence) -> None:
            looking = None if plan.tale else talk.look(question)
            facts = "" if looking is None else await looking
            if self._session.live(fence):
                prompt, functions = self._prompt(question, plan, facts)
                await self._think(fence, prompt, answer, tags, functions, settled=settled)

        self._session.spawn(self._fence, think)
        self._at(hurry, self._hurry)
        await self._signal.until(lambda: answer.begun or answer.complete or self._hurried)
        if not (answer.begun or answer.complete):
            await self._fill(answer)
        if not await answer.start():
            if not self._aside and (words := talk.modes.silent(plan, tags.latest)):
                if await self._say(kind, words):
                    talk.modes.played(plan, tags.latest)
                    return self._wire.turn_end(Outcome.OK, following)
            await self._say(kind, pack.replies.APOLOGIES)
            return self._wire.turn_end(Outcome.FAILED, Next.IDLE)
        spoken.progress(await self._reply(kind, answer, spoken.progress))
        if talk.tools is not None:
            talk.tools.asked()
        if not self._aside:
            talk.modes.played(plan, tags.latest)
        return self._wire.turn_end(Outcome.OK, following)

    async def _refuse(self, plan: Plan, said: str) -> str:
        """In place of the model. It is no answer, so nothing keeps it or goes on from it."""
        if not said:
            raise RuntimeError("the model may not be asked")
        talk = self._talk
        talk.modes.refused(plan)
        talk.history.started = True
        self._wire.answers("")
        self._speaker.style = talk.modes.tempo.style(tale=False)
        return await self._canned(Role.ANSWER, (said,), Next.IDLE)

    def _prompt(self, question: str, plan: Plan, facts: str) -> tuple[Prompt, Functions]:
        talk = self._talk
        now = talk.today(question)
        room = TEXT_BYTES - json_bytes(question) - json_bytes(now)
        now = now if room >= 0 else ""
        room -= json_bytes(note := " ".join(filter(None, (facts, plan.note))))
        # A question that leaves no room for a note is a long one of its own.
        note = note if room >= 0 else ""
        functions: Functions = ()
        if talk.tools is not None and talk.tools.size <= room:
            functions = talk.tools.functions
            room -= talk.tools.size
        context = talk.history.context(room)
        return Prompt(
            talk.scope, self._fence, question, context, talk.persona, note, plan.tale, now
        ), functions

    async def _think(
        self,
        fence: Fence,
        prompt: Prompt,
        answer: Script[S],
        tags: Tags,
        functions: Functions,
        *,
        settled: bool,
    ) -> None:
        tools = self._talk.tools
        segmenter = self._talk.voice.segmenter()

        def add(segments: Iterable[S]) -> None:
            for segment in segments:
                self._session.mark(fence, "server_first_speakable_segment")
                answer.add(segment)
                self._withdraw_filler()

        def emit(owner: Fence, text: str) -> bool:
            if not self._session.live(owner):
                return False
            nonlocal segmenter
            for said in tags.feed(text):
                if said is None:  # A report. What was said before it is complete.
                    add(segmenter.finish())
                    segmenter = self._talk.voice.segmenter()
                else:
                    add(segmenter.feed(said))
            return True

        patience = Patience(self._clock)
        calls: tuple[ToolCall, ...] = ()
        asking = not settled
        while asking:
            try:
                calls = await self._talk.gateway.stream(
                    self._session, fence, prompt, emit, functions
                )
                asking = False
            except GatewayError:
                asking = await patience.again()
        # A failed model has fenced the turn, but the cancellation needs an await to arrive.
        if not self._session.live(fence):
            return
        add(segmenter.feed(tags.finish()))
        add(segmenter.finish())
        if tools is not None and (settled or calls):
            # One sentence may answer a riddle and ask for the lamp. Then both count.
            self._aside = settled or not (answer.begun and tags.latest)
            if calls and self._aside:
                self._talk.modes.game.skip()
            said = await tools.run(
                fence.turn, lambda: self._session.live(fence), prompt.text, calls
            )
            if not self._session.live(fence):
                return
            for segment in self._talk.voice.segments(said):
                answer.add(segment, beside=not prompt.tale)
        answer.finish()
        self._withdraw_filler()

    async def _fill(self, answer: Script[S]) -> None:
        segments = self._talk.voice.segments(self._talk.phrase(pack.replies.FILLERS))
        self._filler = filler = Filler(segments, self._wire, self._signal)
        self._speaker.fill(filler)
        if await filler.ready() and not (answer.begun or answer.complete):
            await self._play(Role.FILLER, filler, lambda _: None)

    def _withdraw_filler(self) -> None:
        """The answer has begun, or will never come. No failing filler may reach either."""
        if self._filler is not None:
            self._filler.withdraw()

    async def _say(self, role: Role, choices: tuple[str, ...], *, kept: bool = True) -> bool:
        """One of our own phrases. False means that nobody heard it. `kept` can be said again."""
        spoken = Spoken("")
        if kept:
            self._talk.modes.latest.open(spoken)
        script = self._script(spoken)
        for segment in self._talk.voice.segments(self._talk.phrase(choices)):
            script.add(segment)
        script.finish()
        try:
            audible = await script.start()
        except Refused:
            return False
        return audible and await self._reply(role, script, spoken.progress) > 0

    def _script(self, spoken: Spoken) -> Script[S]:
        self._talk.modes.latest.last = spoken
        return Script(self._speaker, self._wire, self._signal, spoken)

    async def _reply(self, role: Role, script: Script[S], progress: Callable[[int], None]) -> int:
        def heard(played: int) -> None:
            self._audible = self._audible or played > 0
            progress(played)

        self._at(self._clock.now + REPLY_US, self._expire)
        self._timers.append(self._talk.jobs.create_task(self._limit_pauses(script)))
        return await self._play(role, script, heard)

    async def _play(
        self, role: Role, audio: AsyncIterator[bytes], progress: Callable[[int], None]
    ) -> int:
        last = 0

        def advanced(played: int) -> None:
            """Only new sound is activity, and at once: a lost socket tells no end."""
            nonlocal last
            if played > last:
                last = played
                self._talk.active(self._clock.now)
            progress(played)

        try:
            return await self._wire.play(role, audio, advanced)
        finally:  # Also when a cancel cut it off.
            self._talk.quiet_at = self._clock.now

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

    async def _limit_pauses(self, script: Script[S]) -> None:
        """No layer below limits the wait for PCM, not even with a partial frame in hand."""
        while self._session.live(self._fence):
            since = script.waiting_since
            due = (self._clock.now if since is None else since) + PAUSE_US
            if self._clock.now >= due:
                self._expire()
            else:
                await wait_until(self._clock, due)

    def _expire(self) -> None:
        self._session.trace.increment("timeouts")
        self._session.cancel(self._fence, self._timeout)
