"""The reader of one open socket. It decides what a message of the device means here and now."""

from asyncio import Event, TaskGroup, sleep
from collections.abc import Callable
from typing import Protocol

from mikrobi.adapters.v1.control import ControlError, parse_control
from mikrobi.adapters.v1.hello.negotiation import Selection
from mikrobi.adapters.v1.media.streams import Streams
from mikrobi.adapters.v1.media.tracks import End, Frame, Playback
from mikrobi.adapters.v1.media.wire import Header, MediaError, MediaGap
from mikrobi.adapters.v1.turn.shape import Message, check_control
from mikrobi.adapters.v1.turn.wire import Link, Records, Reply, TurnWire
from mikrobi.dialogue.turn.ports import Audio, Cancel, Next, Outcome, Window
from mikrobi.media.input.stream import Audio as Capture
from mikrobi.media.input.stream import InputStream, Silence
from mikrobi.metrics.trace import SPEECH
from mikrobi.sessions.core.ports import (
    Clock,
    Effect,
    Fence,
    Priority,
    Socket,
    TurnWork,
    wait_until,
)
from mikrobi.sessions.core.ports import Frame as Raw
from mikrobi.sessions.core.session import Session

# How long a `wake_event` without a greeting may keep its turn without a `listen_open`.
RESERVE_US = 10_000_000
# The mailbox holds at most 32 effects and delivers one per pass, urgent ones first.
MAIL_PASSES = 64
# metrics-v1.0. A greeting has no upload, recognition or model.
GREETING = SPEECH[SPEECH.index("server_first_speakable_segment") :]


class Turn(TurnWork, Protocol):
    """The dialogue's turn after a `listen_open`."""

    def hear(self, audio: Audio) -> None: ...

    def stop(self, audio: Audio | None, windows: tuple[Window, ...]) -> None: ...

    def drained(self) -> None:
        """The device has confirmed the end of a reply stream."""


class Talk(Protocol):
    """SV-017's Dialogue."""

    @property
    def conversation(self) -> int: ...

    def listen(self, wire: TurnWire, *, manual: bool) -> Turn: ...

    def greet(self, wire: TurnWire) -> TurnWork: ...


class Observed:
    """The session's transport. It tells the adapter what the socket took, and its end.

    Pre: it wraps the resume guard before the handshake writes to it, and serves one socket.
    """

    def __init__(self, socket: Socket) -> None:
        self._socket = socket
        self.taken: Callable[[Raw], None] = lambda frame: None
        self.ended: Callable[[], None] = lambda: None

    async def receive(self) -> Raw:
        return await self._socket.receive()

    async def send(self, frame: Raw, allowed: Callable[[], bool], committed: Effect) -> None:
        def took() -> None:
            self.taken(frame)
            committed()

        await self._socket.send(frame, allowed, took)

    def abort(self, code: int) -> None:
        """Every way out of a session comes through here, whoever ends it."""
        try:
            self._socket.abort(code)
        finally:
            self.ended()


class _Reserved:
    """The work of a turn that waits for its `listen_open`, at most RESERVE_US."""

    def __init__(self, link: Link, wire: TurnWire) -> None:
        self.turn: Turn | None = None
        self._link = link
        self._wire = wire
        self._opened = Event()

    def open(self, turn: Turn) -> None:
        self.turn = turn
        self._opened.set()

    async def __call__(self, fence: Fence, /) -> str:
        timer = self._link.timers.create_task(self._limit(self._link.clock.now + RESERVE_US))
        try:
            await self._opened.wait()
        finally:
            timer.cancel()
        assert self.turn is not None
        return await self.turn(fence)

    async def _limit(self, due: int) -> None:
        session, wire = self._link.session, self._wire
        await wait_until(self._link.clock, due)
        if self.turn is None and session.live(wire.fence):
            session.trace.increment("timeouts")
            session.cancel(wire.fence, wire.cancel(Cancel.TIMEOUT))


class _State:
    """The latest turn. It stays addressable after its end for controls that crossed it."""

    def __init__(self, wire: TurnWire, reserved: _Reserved | None = None) -> None:
        self.wire = wire
        self.reserved = reserved  # Until the one `listen_open` that this turn allows.
        self.turn: Turn | None = None
        self.answered = False  # D's cancel came.
        self.over = False  # D's cancel or cancelled came, so it opens nothing in this turn.


class Adapter:
    """See the package contract. Everything here runs on the loop that owns the session."""

    def __init__(
        self,
        socket: Observed,
        session: Session,
        clock: Clock,
        selection: Selection,
        timers: TaskGroup,
        records: Records,
        talk: Talk,
        service: Callable[[Message, str], None],
        finish: Callable[[str, int], None],
        new_input: Callable[[int, int], InputStream] = InputStream,
    ) -> None:
        caps = frozenset(selection.caps)
        profile = selection.up, selection.down, selection.max_payload
        self._streams = Streams(*profile, silence="silence" in caps, new_input=new_input)
        self._link = Link(
            session,
            clock,
            self._streams,
            timers,
            records,
            lambda: talk.conversation,
            selection.sid,
            caps,
        )
        self._session = session
        self._records = records
        self._talk = talk
        self._service = service
        self._finish = finish
        self._state: _State | None = None
        self._uploads = -1  # The newest upload ID that the device has used.
        self._discarded = 0
        socket.taken = self._taken
        socket.ended = self._streams.close

    async def run(self) -> None:
        """Pre: inside session.open(). Read until the session ends. Transport errors raise."""
        while self._session.check():
            try:
                frame = await self._session.receive()
            except EOFError:
                return
            await self.receive(frame)

    async def receive(self, frame: Raw, *, raw_text: bool = False) -> None:
        """Take one message. Pass raw_text for undecoded text. Call it again when it returns."""
        if not self._session.check():
            return
        try:
            if isinstance(frame, bytes) and not raw_text:
                await self._media(frame)
            else:
                await self._control(frame)
        except (ControlError, MediaError) as error:
            self._fatal(error)

    @property
    def discarded(self) -> int:
        """Messages that a fence, a close or a repeat explained away."""
        return self._discarded + self._streams.discarded

    @property
    def speaking(self) -> bool:
        """The device plays now, as it reported. Queued or sent audio is not speech yet."""
        state = self._open()
        playback = state.wire.replies[-1].playback if state and state.wire.replies else None
        return bool(playback and playback.played and not playback.drained)

    def _taken(self, frame: Raw) -> None:
        if self._state is not None:
            self._state.wire.committed(frame)

    def _fatal(self, error: ControlError | MediaError) -> None:
        """ERR-1. The message is best effort, the close number is not."""
        if self._session.check():
            self._finish(self._link.control("error", code=error.code, fatal=True), error.close)
            self._session.close(error.close)

    def _open(self) -> _State | None:
        """The latest turn while it is active on the wire. Otherwise its streams are retired.

        A turn_end ends it when the socket takes it. Before that the turn's work is over and
        the session's fence is not live any more, but the device cannot know of any end.
        """
        state, session = self._state, self._session
        if state is not None and session.check():
            if session.local_deadline_us is None and not state.wire.told:
                return state
        self._streams.fence()
        return None

    def _capturing(self, state: _State) -> bool:
        """The upload still takes audio. After it only playback can keep Streams busy."""
        return self._streams.busy and not state.wire.replies

    def _known(self, message: Message) -> int:
        """IDS-1. Every control but an opener names a turn that exists."""
        latest = self._state.wire.number if self._state else 0
        turn = int(message.get("turn", latest))
        if turn > latest:
            raise ControlError()
        return turn

    # Media and the controls of a live turn

    async def _within(self, state: _State, step: Effect) -> bool:
        """Run one input inside the turn before the next one is read. False: fenced first.

        While a turn_end waits for the line, the input is still judged, because its turn is not
        over for the device (CLO-4). The turn closed its upload before, so it hears nothing.
        """
        done = False

        def effect() -> None:
            nonlocal done
            done = True
            step()

        fence = state.wire.fence
        if self._session.live(fence) and self._session.post(fence, effect):
            for _ in range(MAIL_PASSES):
                if done or not self._session.live(fence):
                    break
                await sleep(0)
        if done:
            return True
        if self._session.live(fence):
            self._overrun(state)
        if self._open() is not state:
            return False
        step()
        return True

    def _overrun(self, state: _State) -> None:
        """No capture is spliced, so the device has to repeat it and learns that first.

        Both messages use the reserved lane, which keeps their order and passes what waits
        for the line. The fence follows in the same step, and its cutoff covers both.
        """
        session, wire = self._session, state.wire
        if self._capturing(state):
            retry = self._link.control("error", code="retry_capture", fatal=False)
            if not session.send(session.socket_fence, retry, Priority.HEALTH):
                session.close(1011)  # The loss of the socket tells the device as well.
        session.cancel(wire.fence, wire.frame("cancel", reason="backpressure"))

    def _streamed[T](
        self, state: _State, call: Callable[[], T | None], then: Callable[[T], None]
    ) -> None:
        """One step of Streams with its three ways to fail. The rest belongs to the turn."""
        try:
            result = call()
        except MediaGap:
            self._session.trace.increment("sample_gaps")
            self._session.cancel(state.wire.fence, state.wire.cancel(Cancel.MEDIA_GAP))
        except MediaError as error:
            self._fatal(error)
        except Exception:  # Our own decoder or detector. This socket can hear nothing more.
            self._session.close(1011)
        else:
            if result is not None:
                then(result)

    async def _media(self, raw: bytes) -> None:
        state = self._open()
        header = Header.parse(raw, self._streams.up.max_payload)
        if state is None or header.stream != state.wire.upload or not self._capturing(state):
            self._streams.receive(raw)  # Retired or illegal. The header decides (MED-2).
            return

        def step() -> None:
            self._streamed(state, lambda: self._streams.receive(raw), heard)

        def heard(frame: Frame) -> None:
            self._usable(state, frame.audio)
            self._hear(state, frame.audio)

        # Dated here, so that the wait for the turn's mailbox counts.
        self._session.mark(state.wire.fence, "server_packet_received")
        if not await self._within(state, step):
            self._streams.receive(raw)  # Fenced meanwhile, so it is late.

    def _hear(self, state: _State, audio: Audio | None) -> None:
        if audio is not None and state.turn is not None:
            state.turn.hear(audio)
            state.wire.forget()  # Now, because the socket may be lost before the turn ends.

    def _usable(self, state: _State, audio: Capture | None) -> None:
        """Decoded capture only. The projection of speech counts from where it starts."""
        if audio is not None:
            self._session.mark(state.wire.fence, "server_first_usable_pcm", sample=audio.start)

    async def _in_turn(self, m: Message) -> None:
        """Controls of an active turn only. A fence explains a late one (FEN-5)."""
        state = self._open()
        if self._known(m) != (state.wire.number if state else 0):
            self._discarded += 1
            return
        assert state is not None
        match m["type"]:
            case "playout":
                self._playout(state, m)
            case "silence" | "listen_close" if not self._capturing(state):
                self._apply(state, m)  # The turn hears nothing of it, so nothing may yield.
            case "silence" | "listen_close":
                if not await self._within(state, lambda: self._apply(state, m)):
                    self._discarded += 1
            case _:
                self._hint(state, m["stream"])

    def _apply(self, state: _State, m: Message) -> None:
        streams, stream = self._streams, m["stream"]
        match m["type"]:
            case "silence":

                def heard(audio: Silence) -> None:
                    self._hear(state, audio)

                span = m["sample"], m["samples"]
                self._streamed(state, lambda: streams.silence(stream, *span), heard)
            case _:

                def closed(end: End) -> None:
                    assert state.turn is not None
                    self._usable(state, end.audio)
                    state.turn.stop(end.audio, end.windows)
                    state.wire.forget()

                close = m["reason"], m["packets"], m["samples"]
                self._streamed(state, lambda: streams.listen_close(stream, *close), closed)

    def _hint(self, state: _State, stream: int) -> None:
        """`speech_*` changes nothing, but its stream must exist (IDS-3)."""
        if stream > self._uploads:
            raise ControlError()
        if stream != state.wire.upload or not self._capturing(state):
            self._discarded += 1

    def _playout(self, state: _State, m: Message) -> None:
        """MED-9. Judged by what the socket has taken when the report arrives.

        So nothing may yield before this. A later look would accept a report that was false,
        and could miss the stall limit of the output for one that came in time.
        """
        names = ("accepted", "played", "queued_ms", "underruns", "drained")
        report = [m[name] for name in names]
        self._streamed(
            state,
            lambda: self._streams.playout(m["stream"], *report),
            lambda playback: self._played(state, playback, m["queued_ms"]),
        )

    def _played(self, state: _State, playback: Playback, queued_ms: int) -> None:
        wire = state.wire
        reply = wire.replies[-1]
        taken = False
        try:
            if reply.output is not None and reply.token is not None:
                position = playback.accepted, playback.played, queued_ms
                taken = reply.output.playout(reply.token, *position, playback.drained)
            wire.report(reply, playback.played)
            if taken and playback.drained and state.turn is not None:
                # In this step, so that no cancel comes between a farewell and its effect.
                state.turn.drained()
                wire.forget(own=True)
        except Exception:  # A fault of the dialogue costs its turn, as in the mailbox.
            self._session.cancel(wire.fence, wire.cancel(Cancel.TIMEOUT))

    # Openers

    async def _follow(self, number: int) -> TurnWire | None:
        """IDS-1 and TRN-2. The wire of the next turn, or None if the session ended meanwhile."""
        if number != (self._state.wire.number if self._state else 0) + 1:
            raise ControlError()
        settled = await self._session.settled()
        if not self._session.check():
            return None
        if not settled:
            raise ControlError()
        return TurnWire(self._link, number)

    def _start(
        self,
        wire: TurnWire,
        work: TurnWork,
        state: _State,
        applicable: tuple[str, ...] = SPEECH,
    ) -> None:
        async def fenced(fence: Fence, /) -> str:
            try:
                return await work(fence)
            except BaseException:  # The fence or a fault. Either one retires the streams.
                self._streams.fence()
                raise
            finally:
                wire.forget()

        self._state = state
        failure = wire.cancel(Cancel.TIMEOUT)
        wire.fence = self._session.start(wire.number, fenced, failure, applicable=applicable)

    async def _wake(self, m: Message) -> None:
        wire = await self._follow(m["turn"])
        if wire is None:
            return
        if m["greeting"]:
            self._start(wire, self._talk.greet(wire), _State(wire), GREETING)
            return
        reserved = _Reserved(self._link, wire)
        self._start(wire, reserved, _State(wire, reserved))

    async def _notify(self, m: Message) -> None:
        """SV-039 owns notices. Until then each one is skipped, which the protocol allows."""
        wire = await self._follow(m["turn"])
        if wire is not None:

            async def skip(_: Fence, /) -> str:
                return wire.turn_end(Outcome.FAILED, Next.IDLE)

            self._start(wire, skip, _State(wire), ())

    async def _listen(self, m: Message) -> None:
        number, stream = m["turn"], m["stream"]
        state = self._state
        if state is None or number > state.wire.number:
            wire = await self._follow(number)
            if wire is None:
                return
            state = _State(wire)
            turn = self._capture(state, m)
            self._start(wire, turn, state)
            return
        reserved, state.reserved = state.reserved, None
        if number != state.wire.number or reserved is None or state.over:
            raise ControlError()
        if self._open() is None:
            # Our cancel crossed it. The ID is used up, so that its media is late, not foreign.
            self._streams.skip_upload(stream)
            state.wire.used.add(stream)
            self._uploads = stream
            return
        reserved.open(self._capture(state, m))

    def _capture(self, state: _State, m: Message) -> Turn:
        wire, manual = state.wire, m["mode"] == "manual"
        self._streams.open_upload(m["stream"], m["pre_samples"], manual=manual)
        self._uploads = wire.upload = m["stream"]
        wire.used.add(m["stream"])
        state.turn = self._talk.listen(wire, manual=manual)
        return state.turn

    # Cancellation

    def _trigger(self, state: _State, m: Message) -> None:
        """IDS-3. The diagnostic stream of a cancel or error is one that the turn used."""
        if m.get("stream", 0) not in {0, *state.wire.used}:
            raise ControlError()

    def _cancel(self, m: Message) -> None:
        state, turn = self._state, self._known(m)
        assert state is not None
        if turn < state.wire.number or state.answered:
            self._discarded += 1
            return
        if state.over:
            raise ControlError()  # FEN-2. D had already answered our cancel.
        self._trigger(state, m)
        state.answered = state.over = True
        self._session.peer_cancel(state.wire.fence, state.wire.frame("cancelled"))
        self._streams.fence()

    def _cancelled(self, m: Message) -> None:
        state, turn = self._state, self._known(m)
        assert state is not None
        if turn == state.wire.number and self._open() is not None:
            raise ControlError()
        if turn < state.wire.number or not state.wire.asked:
            self._discarded += 1
            return
        reply = self._reported(state, m)
        state.over, state.wire.asked = True, False
        if self._session.acknowledge(state.wire.fence) and reply is not None:
            state.wire.report(reply, m["played"])

    def _reported(self, state: _State, m: Message) -> Reply | None:
        """FEN-3. The stream whose position the device reports, judged by what was committed."""
        replies = state.wire.replies
        named = m.get("playback_stream")
        latest = replies[-1].playback if replies else None
        if latest and state.answered and not latest.reported and named != latest.stream:
            replies = replies[:-1]  # D had cancelled too and never saw the last media_begin.
        if not replies:
            if named is not None:
                raise ControlError()
            return None
        playback = replies[-1].playback
        assert playback is not None
        if named != playback.stream or not playback.may_stop_at(m["played"]):
            raise ControlError()
        return replies[-1]

    # Session

    async def _control(self, raw: Raw) -> None:
        m = check_control(parse_control(raw), self._link.sid, self._link.caps)
        kind = m["type"]
        if kind == "goodbye" or (kind == "error" and m["fatal"]):
            if kind == "goodbye":
                self._records.confirm()
            self._session.close()
            return
        match kind:
            case "wake_event":
                await self._wake(m)
            case "notify":
                await self._notify(m)
            case "listen_open":
                await self._listen(m)
            case "cancel":
                self._cancel(m)
            case "cancelled":
                self._cancelled(m)
            case "error":
                self._error(m)
            case "health" | "timing":
                self._telemetry(m)
            case "capabilities" | "result" | "job" | "job_ack":
                self._known(m)
                self._service(m, raw.decode() if isinstance(raw, bytes) else raw)
            case _:
                await self._in_turn(m)
        if self._session.check():
            self._records.confirm()

    def _error(self, m: Message) -> None:
        """ERR-3. Information only."""
        if "turn" in m:
            state = self._open()
            if self._known(m) != (state.wire.number if state else 0):
                self._discarded += 1
            else:
                assert state is not None
                self._trigger(state, m)

    def _telemetry(self, m: Message) -> None:
        """SES-4 and ENV-6. A turn has timing once the device can know that it is over."""
        state = self._state
        over = state is not None and (state.wire.told or state.answered)
        retired = state.wire.number - (not over) if state else 0
        try:
            if m["type"] == "health":
                self._records.health(m["uptime_ms"], m["counters"])
            else:
                self._records.timing(m["turn"], retired, m["marks"])
        except ValueError:
            raise ControlError() from None
