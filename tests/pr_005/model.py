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
OWN_TURN_CHECK = {"media", "error", "cancel", "cancelled", "wake_event", "notify", "listen_open"}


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
    caps: tuple[str, ...] = (*MANDATORY, "silence", "tools", "expressions", "resume")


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
    offered = (
        ack["minor"] <= hello["minor"]
        and ack["up"] in hello["up"]
        and ack["down"] in hello["down"]
        and 512 <= ack["max_payload"] <= hello["max_payload"]
        and ack["caps"] == [name for name in hello["caps"] if name in ack["caps"]]
        and set(MANDATORY) <= set(ack["caps"]) <= set(hello["caps"]) - {"overlap"}
        and (ack["resume_state"] == "fresh" or {"resume"} <= set(ack["caps"]) & hello.keys())
    )
    fatal_unless(offered, "NEG-5", "unsupported_profile")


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
    last: Message | None = None


@dataclass
class Turn:
    """The most recently opened turn. It stays readable after it retires."""

    id: int = 0
    phase: str = "idle"  # reserved, capture, thinking, reply, playing or draining
    upload: int = 0
    mode: str = "auto"
    pre: int = 0
    crossed: bool = False  # An open that crossed the fence has already used its ID.
    boundary: tuple[int, int] = (0, 0)  # Packets and valid samples of the closed upload.
    peer_close: tuple[str, int, int] | None = None
    final_text: bool = False
    outputs: list[Stream] = field(default_factory=list)  # Playback streams, latest last.

    def allows(self, outcome: str) -> bool:
        spoke = any(stream.played for stream in self.outputs)
        if outcome == "ok":
            return spoke
        if outcome == "empty":
            return self.phase == "thinking" and self.upload > 0 and not self.final_text
        return outcome == "failed" or spoke or not self.outputs


class Endpoint:
    outgoing = ""  # Direction of the media this endpoint sends.
    incoming = ""

    def __init__(self) -> None:
        self.state = "closed"  # closed, negotiating or open
        self.now_ms = 0
        self.effects: list[Message] = []
        self.inspect: Callable[[Message], bool] = lambda _media: True  # Opus packet check.
        self._reset("", 20, 20, ())

    def _reset(self, sid: str, up: int, down: int, caps: tuple[str, ...]) -> None:
        self.sid, self.caps = sid, caps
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
        self.effects.append({"effect": "send", "message": {"type": kind, **fields}})

    def _send_turn(self, kind: str, /, **fields: Any) -> None:
        self._send(kind, turn=self.turn.id, **fields)

    def _receive(self, m: Message) -> None:
        kind = m["type"]
        if self.state == "closed":
            discard("SES-3")
        handler = getattr(self, f"on_{kind}", None)
        if kind in {"hello", "hello_ack"} or self.state == "negotiating":
            allowed = self.state == "negotiating" and kind in {"hello", "hello_ack", "error"}
            fatal_unless(allowed and handler is not None, "NEG-1")
        elif kind in CORRELATED:
            fatal_unless(m.get("turn", 0) <= self.turn.id, "IDS-1")
            return
        elif kind not in OWN_TURN_CHECK:
            turn = m.get("turn", self.turn.id)
            fatal_unless(turn <= self.turn.id, "IDS-1")
            if "turn" in m and kind != "media_begin" and not self._is_active(turn):
                discard("FEN-5")
        fatal_unless(handler is not None, "ENV-4")
        assert handler is not None
        handler(m)

    def _is_active(self, turn: int) -> bool:
        return self.active and turn == self.turn.id

    # Turn and stream identity

    def _next_stream(self, way: str) -> int:
        return self.opened[way] + 2 if self.opened[way] else 2 - PARITY[way]

    def _open_turn(self, turn: int, phase: str) -> None:
        self.turn = Turn(turn, phase)
        self.active, self.awaiting, self.acked = True, False, False

    def _open_stream(self, way: str, stream: int) -> None:
        self.opened[way] = stream
        self.streams[way] = opened = Stream(stream, self.frame[way])
        if way == "down":
            self.turn.outputs.append(opened)

    def _retire_open(self, way: str, turn: int, stream: int) -> NoReturn:
        """Only an open that crossed this side's own unsettled cancel still consumes its ID."""
        crossing = turn == self.turn.id and self.awaiting and not self.turn.crossed
        fatal_unless(crossing and not (way == "up" and self.turn.upload), "FEN-5")
        fatal_unless(stream == self._next_stream(way), "IDS-2")
        self.opened[way], self.turn.crossed = stream, True
        discard("FEN-5")

    def _lookup(self, way: str, stream: int, code: str = "invalid_control") -> Stream:
        known = 0 < stream <= self.opened[way] and stream % 2 == PARITY[way]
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
        fatal_unless(m["stream"] == self.turn.upload, "IDS-3")
        if self.turn.peer_close is not None:
            fatal_unless(close == self.turn.peer_close, "CLO-4")
            discard("CLO-4")
        self.turn.peer_close = close

    # Fencing

    def _fence(self) -> None:
        self.active = False
        self.streams = {"up": None, "down": None}

    def _cancel(self, reason: str) -> None:
        self._fence()
        self.awaiting = True
        self._send_turn("cancel", reason=reason)

    def _acknowledge(self) -> None:
        self.acked = True
        self._send_turn("cancelled")

    def do_cancel(self, reason: str) -> None:
        refuse_unless(self.state == "open" and self.active, "FEN-2")
        self._cancel(reason)

    def on_cancel(self, m: Message) -> None:
        fatal_unless(m["turn"] <= self.turn.id, "IDS-1")
        if m["turn"] < self.turn.id or self.acked:
            discard("FEN-3")
        self._fence()
        self._acknowledge()

    def on_cancelled(self, m: Message) -> None:
        fatal_unless(m["turn"] <= self.turn.id and not self._is_active(m["turn"]), "FEN-3")
        if m["turn"] < self.turn.id or not self.awaiting:
            discard("FEN-3")
        self._check_report(m)
        self.awaiting = False

    def _check_report(self, m: Message) -> None:
        """Hook for the server, which validates the playback that a device reports."""

    # Session end

    def _end_session(self) -> None:
        self._fence()
        self.state, self.sid = "closed", ""

    def do_disconnect(self) -> None:
        self._end_session()

    def on_goodbye(self, _m: Message) -> None:
        self._end_session()

    def on_error(self, m: Message) -> None:
        if m["fatal"]:
            self._end_session()
        elif "turn" in m and not self._is_active(m["turn"]):
            fatal_unless(m["turn"] <= self.turn.id, "IDS-1")
            discard("FEN-5")
