"""Pure reference model of contracts/v1/lifecycle.md for one device or server endpoint.

`step(event)` returns a verdict, the rule that decided it, and the visible effects. Preconditions
raise an Outcome before any state changes. `check()` asserts the invariants after every step.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, NoReturn

Message = dict[str, Any]

U32_MAX = 2**32 - 1
RESUME_WINDOW_MS = 60_000
RATE = {"up": 16_000, "down": 24_000}
PARITY = {"up": 1, "down": 0}
MANDATORY = ("half_duplex", "cancel", "playout")
# `turn` only correlates these. They never change turn state.
CORRELATED = {"health", "timing", "capabilities", "result", "job", "job_ack"}
# Media has no turn field. The other handlers must also see a retired turn.
OWN_TURN_CHECK = {"media", "error", "cancel", "cancelled"}
OWN_TURN_CHECK |= {"wake_event", "notify", "listen_open", "media_begin"}
# What a fence leaves in the queue of a blocked writer.
SURVIVES_FENCE = {"cancel", "cancelled", "turn_end", *CORRELATED}
# What an authoritative close withdraws. S has stopped reading the upload.
UPLOAD = {"media", "silence", "speech_start", "speech_progress", "speech_end", "listen_close"}
OPENS_STREAM = {"listen_open", "media_begin"}
# The phase that a control shows to the peer once it is on the wire.
SHOWS = {"listen_open": "capture", "listen_close": "thinking", "reply_begin": "reply"}
SHOWS |= {"media_begin": "playing", "media_end": "draining"}


@dataclass(frozen=True)
class Receive:
    """One decoded message from the peer. Media carries seq, sample, final and a payload."""

    message: Message


@dataclass(frozen=True)
class Do:
    """One local decision or callback. A callback carries the sid, turn and stream it serves."""

    action: str
    args: Message = field(default_factory=dict)


Event = Receive | Do


@dataclass(frozen=True)
class Step:
    """verdict: accept, discard, cancel_turn, fatal (remote input) or refuse (local input)."""

    verdict: str
    rule: str = ""
    effects: tuple[Message, ...] = ()
    code: str = ""
    close: int = 0


class Outcome(Exception):
    def __init__(self, verdict: str, rule: str, code: str = "", close: int = 0) -> None:
        super().__init__(f"{rule}: {verdict} {code}")
        self.verdict, self.rule, self.code, self.close = verdict, rule, code, close


def discard(rule: str) -> NoReturn:
    raise Outcome("discard", rule)


def refuse_unless(condition: bool, rule: str) -> None:
    if not condition:
        raise Outcome("refuse", rule)


def fatal_unless(
    condition: bool, rule: str, code: str = "invalid_control", close: int = 1002
) -> None:
    if not condition:
        raise Outcome("fatal", rule, code, close)


@dataclass(frozen=True)
class Policy:
    """What the server implements and authorizes for the admitted principal."""

    board: str = "t25s"
    minor: int = 0
    durations: tuple[int, ...] = (20, 60)
    max_payload: int = 512
    caps: tuple[str, ...] = (*MANDATORY, "silence", "tools", "expressions", "resume", "schedule")


def select_profile(hello: Message, policy: Policy) -> Message:
    fatal_unless(hello["board"] == policy.board, "NEG-6", "policy", 1008)
    common = [[ms for ms in hello[way] if ms in policy.durations] for way in ("up", "down")]
    caps = [name for name in hello["caps"] if name in policy.caps]
    supported = all(common) and hello["max_payload"] in range(512, 1276)
    fatal_unless(supported, "NEG-3", "unsupported_profile")
    fatal_unless(set(MANDATORY) <= set(caps), "NEG-4", "unsupported_profile")
    return {
        "minor": min(hello["minor"], policy.minor),
        "up": common[0][0],
        "down": common[1][0],
        "max_payload": min(hello["max_payload"], policy.max_payload),
        "caps": caps,
    }


def confirm_selection(hello: Message, ack: Message) -> None:
    """The device checks what was offered. Only the server knows which offers it supports."""
    offer = hello.get("resume")
    offered = (
        ack["minor"] <= hello["minor"]
        and ack["up"] in hello["up"]
        and ack["down"] in hello["down"]
        and 512 <= ack["max_payload"] <= hello["max_payload"]
        and ack["caps"] == [name for name in hello["caps"] if name in ack["caps"]]
        and set(MANDATORY) <= set(ack["caps"]) <= set(hello["caps"]) - {"overlap"}
        and (ack["resume_state"] == "fresh") == (offer is None or "resume" not in ack["caps"])
        and (offer is None or ack["sid"] != offer["sid"])
    )
    fatal_unless(offered, "NEG-5", "unsupported_profile")


@dataclass
class Prefix:
    """What the socket has taken of a stream that this side sends. The peer knows no more."""

    packets: int = 0
    position: int = 0
    held: bool = False
    ended: bool = False
    # Every (packets, position) reached with a whole frame or `silence`.
    path: list[tuple[int, int]] = field(default_factory=lambda: [(0, 0)])

    def extend(self, m: Message, frame: int) -> None:
        if m["type"] == "media_end":
            self.position, self.ended = m["samples"], True
        elif m["type"] == "media" and m["final"]:
            self.packets, self.held = self.packets + 1, True
        elif m["type"] in {"media", "silence"}:
            self.packets += m["type"] == "media"
            self.position += m.get("samples", frame)
            self.path.append((self.packets, self.position))

    def playable(self, packets: int, frame: int) -> int:
        """Samples in the first packets. A padded frame counts once its end was announced."""
        whole = min(packets, self.packets - self.held) * frame
        return self.position if packets == self.packets and self.ended else whole


@dataclass
class Stream:
    id: int
    frame: int
    packets: int = 0
    position: int = 0  # Exclusive end of valid samples, without a held padded frame.
    held: bool = False  # A padded frame was sent or accepted and awaits its end control.
    ended: bool = False
    played: int = 0
    reported: int | None = None  # Packets the device has reported as accepted.
    underruns: int = 0
    role: str = ""
    last: Message | None = None
    sent: Prefix = field(default_factory=Prefix)  # Only used by the sender.

    def extends_to(self, packets: int, samples: int, pre: int, silence: bool) -> bool:
        """Whether the peer can have ended here, given what was accepted from it."""
        more, gain = packets - self.packets, samples - self.position
        if self.held:
            return more == 0 and 0 < gain < self.frame
        frames = -(-gain // self.frame)
        short = gain % self.frame > 0
        if gain < 0 or not short <= more <= frames:
            return False
        # Silence needs the capability and may not start inside the pre-roll (MED-7).
        whole = self.position + (more - short) * self.frame
        return frames == more or (silence and whole >= pre)


@dataclass
class Turn:
    """The most recently opened turn. It stays readable after it retires."""

    id: int = 0
    # reserved, capture, thinking, reply, playing or draining, as decided on this side.
    phase: str = "idle"
    # The phase as committed and received messages show it. Only this binds the peer.
    shown: str = "idle"
    opener: str = "answer"  # greeting, notice, or answer for a turn with an upload
    kind: str = ""  # Of the reply.
    capture: Stream | None = None
    reserved: bool = False  # Opened by a wake_event that announced a `listen_open`.
    upload: int = 0
    work: int = 0  # Local token of the capture. Unlike the IDs it is never used again (FEN-6).
    mode: str = "auto"
    pre: int = 0
    streams: set[int] = field(default_factory=set)  # Every ID that the turn used on the wire.
    peer_close: tuple[str, int, int] | None = None
    final_text: bool = False
    outputs: list[Stream] = field(default_factory=list)  # Playback streams, latest last.

    @property
    def main(self) -> Stream | None:
        """The one stream that carries the reply itself."""
        return self.outputs[-1] if self.outputs and self.outputs[-1].role != "filler" else None

    def replies(self) -> tuple[str, ...]:
        return ("answer", "story") if self.opener == "answer" else (self.opener,)

    def admits(self, role: str, phase: str) -> bool:
        """TRN-4: fillers, then one stream of the reply's own kind."""
        filler = role == "filler" and self.kind in {"answer", "story"}
        return phase == "reply" and self.main is None and (filler or role == self.kind)

    def allows(self, outcome: str, following: str, phase: str) -> bool:
        """TRN-5: what can have happened in this turn."""
        spoke = self.main is not None and self.main.played > 0
        silent = phase == "thinking" and self.upload > 0 and not self.final_text
        fits = {
            "ok": spoke,
            "empty": silent and following != "sleep",
            "busy": self.main is None,
            "expired": self.main is None or spoke,
            "failed": True,
        }
        return (
            phase in {"thinking", "reply"}
            and fits[outcome]
            and (self.opener, following) != ("notice", "listen")
        )


class Endpoint:
    outgoing = ""  # Direction of the media this endpoint sends.
    incoming = ""

    def __init__(self) -> None:
        self.state = "closed"  # closed, negotiating or open
        self.now_ms = 0
        self.effects: list[Message] = []
        self.blocked = False  # The socket takes nothing now, so messages wait uncommitted.
        self.queue: list[Message] = []
        self.before = (Turn(), False)  # The previous turn, in case the open is withdrawn.
        self.inspect: Callable[[Message], bool] = lambda _media: True  # Opus packet check.
        self._reset("", 20, 20, ())

    def _reset(self, sid: str, up: int, down: int, caps: tuple[str, ...]) -> None:
        self.sid, self.caps, self.queue, self.blocked = sid, caps, [], False
        self.frame = {"up": up * RATE["up"] // 1000, "down": down * RATE["down"] // 1000}
        self.turn = Turn()
        self.active = self.awaiting = self.acked = False
        self.opened = {"up": 0, "down": 0}
        self.streams: dict[str, Stream | None] = {"up": None, "down": None}

    def step(self, event: Event, now_ms: int = 0) -> Step:
        self.now_ms, self.effects = now_ms, []
        result = Step("accept")
        try:
            if isinstance(event, Do):
                getattr(self, f"do_{event.action}")(**event.args)
            else:
                self._receive(event.message)
        except Outcome as out:
            result = Step(out.verdict, out.rule, (), out.code, out.close)
            if out.verdict == "cancel_turn":
                self._cancel(out.code)
            elif out.verdict == "fatal":
                self._end_session()
            assert out.verdict != "refuse" or not self.effects, f"{out.rule}: refusal had effects"
        self.check()
        return Step(result.verdict, result.rule, tuple(self.effects), result.code, result.close)

    def check(self) -> None:
        up, down = self.streams["up"], self.streams["down"]
        assert not (up and down), "HDX-1: capture and playback are both open"
        assert self.active or not (up or down), "FEN-1: a retired turn owns a stream"
        assert not (self.active and self.awaiting), "TRN-2: a turn opened before settlement"
        for way, stream in self.streams.items():
            if stream:
                assert stream.id == self.opened[way], "IDS-2: the live stream is not the newest"
                assert stream.id % 2 == PARITY[way], "IDS-2: stream parity"
                assert stream.played <= stream.position <= U32_MAX, "MED-4: sample clock"

    @property
    def settled(self) -> int:
        return self.turn.id - (self.active or self.awaiting)

    def _effect(self, effect: str, **values: Any) -> None:
        self.effects.append({"effect": effect, "turn": self.turn.id, **values})

    def _send(self, kind: str, /, **fields: Any) -> None:
        message = {"type": kind, **fields}
        if self.blocked:
            self.queue.append(message)
            self.effects.append({"effect": "queue", "message": message})
        else:
            self._commit(message)

    def _commit(self, m: Message) -> None:
        """The socket takes the message. Only now does it exist for the peer."""
        kind, turn = m["type"], self.turn
        self.effects.append({"effect": "send", "message": m})
        stream = turn.capture if self.outgoing == "up" else next(reversed(turn.outputs), None)
        if stream:
            stream.sent.extend(m, stream.frame)
        if kind in OPENS_STREAM:
            turn.streams.add(m["stream"])
        turn.shown = "reply" if m.get("drained") else SHOWS.get(kind, turn.shown)

    def _waits(self, *kinds: str) -> bool:
        return any(m["type"] in kinds for m in self.queue)

    def _send_turn(self, kind: str, /, **fields: Any) -> None:
        self._send(kind, turn=self.turn.id, **fields)

    def _receive(self, m: Message) -> None:
        kind = m["type"]
        if self.state == "closed":
            discard("SES-3")
        handler = getattr(self, f"on_{kind}", None)
        if kind in {"hello", "hello_ack"} or self.state == "negotiating":
            allowed = self.state == "negotiating" and self._may_start(m)
            fatal_unless(allowed and handler is not None, "NEG-1")
        elif kind in CORRELATED:
            self._correlate(m)
            return
        elif kind not in OWN_TURN_CHECK:
            turn = m.get("turn", self.known_turn)
            fatal_unless(turn <= self.known_turn, "IDS-1")
            if "turn" in m and not self._is_active(turn):
                if turn == self.turn.id and self.awaiting:
                    self._follow(m)
                discard("FEN-5")
        fatal_unless(handler is not None, "ENV-4")
        assert handler is not None
        handler(m)

    def _may_start(self, m: Message) -> bool:
        """NEG-1: what the peer may send before the acknowledgement."""
        raise NotImplementedError

    def _correlate(self, m: Message) -> None:
        fatal_unless(m.get("turn", 0) <= self.known_turn, "IDS-1")

    def _follow(self, m: Message) -> None:
        """Hook for the device: a late control moves the phase that a late open is judged by."""

    @property
    def known_turn(self) -> int:
        """The latest turn that the peer can know of."""
        opener = self._waits("wake_event", "notify")
        opener = opener or (not self.turn.reserved and self._waits("listen_open"))
        return self.turn.id - opener

    def _enter(self, phase: str) -> None:
        """A message from the peer sets the phase on both sides of the writer."""
        self.turn.phase = self.turn.shown = phase

    def _is_active(self, turn: int) -> bool:
        return self.active and turn == self.turn.id

    # Turn and stream identity

    def _next_stream(self, way: str) -> int:
        return self.opened[way] + 2 if self.opened[way] else 2 - PARITY[way]

    def _open_turn(self, turn: int, phase: str) -> None:
        self.before = self.turn, self.acked
        self.turn = Turn(turn, phase, phase)
        self.active, self.awaiting, self.acked = True, False, False

    def _open_stream(self, way: str, stream: int) -> None:
        self.opened[way] = stream
        self.streams[way] = opened = Stream(stream, self.frame[way])
        if way == "down":
            self.turn.outputs.append(opened)
        else:
            self.turn.capture, self.turn.upload = opened, stream
        if way == self.incoming:
            self.turn.streams.add(stream)

    def _retire_open(self, way: str, turn: int, stream: int) -> NoReturn:
        """An open that the peer sent before it saw this side's cancel still uses its ID."""
        needed, following = {"up": ("reserved", "capture"), "down": ("reply", "playing")}[way]
        crossing = turn == self.turn.id and self.awaiting and self.turn.shown == needed
        fatal_unless(crossing, "FEN-5")
        fatal_unless(stream == self._next_stream(way), "IDS-2")
        self.opened[way], self.turn.shown = stream, following
        self.turn.streams.add(stream)
        discard("FEN-5")

    def _check_trigger(self, m: Message) -> None:
        """The diagnostic stream of a cancel or error is one that the turn used."""
        fatal_unless(m.get("stream") in {None, *self.turn.streams}, "IDS-3")

    def _lookup(self, way: str, stream: int, code: str = "invalid_control") -> Stream:
        unsent = any(m["type"] in OPENS_STREAM and m["stream"] == stream for m in self.queue)
        known = 0 < stream <= self.opened[way] and stream % 2 == PARITY[way] and not unsent
        fatal_unless(known, "IDS-3", code)
        live = self.streams[way]
        if live is None or live.id != stream:
            discard("IDS-3")
        return live

    def _callback(self, sid: str, turn: int) -> None:
        live = self.state == "open" and sid == self.sid and self._is_active(turn)
        refuse_unless(live, "FEN-6")

    def _stream_callback(self, way: str, sid: str, turn: int, stream: int) -> Stream:
        self._callback(sid, turn)
        live = self.streams[way]
        refuse_unless(live is not None and live.id == stream, "FEN-6")
        assert live is not None
        return live

    # Media in either direction

    def _emit_media(self, way: str, valid: int, payload: str) -> None:
        stream = self.streams[way]
        assert stream is not None
        final = valid < stream.frame
        fields = {"seq": stream.packets, "sample": stream.position, "final": final}
        self._send("media", stream=stream.id, payload=payload, **fields)
        stream.packets, stream.position = stream.packets + 1, stream.position + valid
        stream.held = final

    def on_media(self, m: Message) -> None:
        stream = self._lookup(self.incoming, m["stream"], "invalid_media")
        if stream.ended:
            discard("IDS-3")
        fatal_unless(self.inspect(m), "MED-3", "invalid_media")
        if m == stream.last:
            discard("MED-5")
        fatal_unless(not stream.held, "MED-6", "invalid_media")
        in_order = (m["seq"], m["sample"]) == (stream.packets, stream.position)
        end = max(stream.packets + 1, stream.position + stream.frame)
        if not in_order or end > U32_MAX:
            raise Outcome("cancel_turn", "MED-4", "media_gap")
        stream.packets, stream.last, stream.held = stream.packets + 1, m, m["final"]
        if not m["final"]:
            stream.position += stream.frame
            self._heard(stream, stream.frame)

    def _heard(self, stream: Stream, samples: int) -> None:
        """Hook for the server, which feeds valid capture to recognition."""

    def _commit_end(self, stream: Stream, m: Message) -> None:
        extra = m["samples"] - stream.position
        exact = 0 < extra < stream.frame if stream.held else extra == 0
        fatal_unless(exact and m["packets"] == stream.packets, "MED-8")
        trimmed = stream.frame - extra if stream.held else 0
        stream.position, stream.held, stream.ended = m["samples"], False, True
        self._report_boundary(stream.id, (stream.packets, stream.position), trimmed)
        if extra:
            self._heard(stream, extra)

    def _report_boundary(self, stream: int, counts: tuple[int, int], trimmed: int = 0) -> None:
        packets, samples = counts
        fields = {"packets": packets, "samples": samples, "trimmed": trimmed}
        self._effect("boundary", stream=stream, **fields)

    def _repeat_close(self, m: Message) -> None:
        close = (m["reason"], m["packets"], m["samples"])
        fatal_unless(m["stream"] in {self.turn.upload} & self.turn.streams, "IDS-3")
        if self.turn.peer_close is not None:
            fatal_unless(close == self.turn.peer_close, "CLO-4")
            discard("CLO-4")
        self.turn.peer_close = close

    # Fencing

    def _fence(self) -> None:
        self.active = False
        self.streams = {"up": None, "down": None}
        self._withdraw({m["type"] for m in self.queue} - SURVIVES_FENCE)

    def _withdraw(self, kinds: set[str]) -> None:
        """What the writer never committed did not happen, so its IDs are free again."""
        way, turn = self.outgoing, self.turn
        dropped = [m for m in self.queue if m["type"] in kinds]
        self.queue = [m for m in self.queue if m["type"] not in kinds]
        for m in dropped:
            if m["type"] in OPENS_STREAM:
                self.opened[way] = max(0, m["stream"] - 2)
                turn.outputs = [stream for stream in turn.outputs if stream.id != m["stream"]]
            if m["type"] in {"wake_event", "notify"} or (
                m["type"] == "listen_open" and not turn.reserved
            ):
                self.turn, self.acked = self.before

    def _cancel(self, reason: str) -> None:
        turn = self.turn.id
        self._fence()
        if self.turn.id != turn:
            return  # The peer never saw this turn.
        self.awaiting = True
        self._send_turn("cancel", reason=reason)

    def _acknowledge(self) -> None:
        self.acked = True
        self._send_turn("cancelled")

    def do_block(self) -> None:
        refuse_unless(self.state == "open", "SES-3")
        self.blocked = True

    def do_unblock(self) -> None:
        self.blocked = False
        waiting, self.queue = self.queue, []
        for m in waiting:
            self._commit(m)

    def do_cancel(self, reason: str) -> None:
        refuse_unless(self.state == "open" and self.active, "FEN-2")
        self._cancel(reason)

    def on_cancel(self, m: Message) -> None:
        fatal_unless(m["turn"] <= self.known_turn, "IDS-1")
        if m["turn"] < self.turn.id or self.acked:
            discard("FEN-3")
        fatal_unless(self.turn.shown != "ended", "FEN-2")
        self._check_trigger(m)
        self._fence()
        self._enter("ended")
        self._acknowledge()

    def on_cancelled(self, m: Message) -> None:
        fatal_unless(m["turn"] <= self.known_turn and not self._is_active(m["turn"]), "FEN-3")
        if m["turn"] < self.turn.id or not self.awaiting or self._waits("cancel"):
            discard("FEN-3")
        self._check_report(m)
        self._enter("ended")
        self.awaiting = False

    def _check_report(self, m: Message) -> None:
        """Hook for the server, which validates the playback that a device reports."""

    # Session end

    def _end_session(self) -> None:
        self._fence()
        self.state, self.sid = "closed", ""
        self.queue, self.blocked, self.awaiting = [], False, False

    def do_disconnect(self) -> None:
        self._end_session()

    def on_goodbye(self, _m: Message) -> None:
        self._end_session()

    def on_error(self, m: Message) -> None:
        if m["fatal"]:
            self._end_session()
        elif "turn" in m:
            fatal_unless(m["turn"] <= self.known_turn, "IDS-1")
            if not self._is_active(m["turn"]):
                discard("FEN-5")
            self._check_trigger(m)
