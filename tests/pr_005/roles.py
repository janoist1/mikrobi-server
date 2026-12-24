"""Device and server halves of the reference model."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

from tests.pr_005.model import (
    MANDATORY,
    RATE,
    RESUME_WINDOW_MS,
    U32_MAX,
    UPLOAD,
    Endpoint,
    Message,
    Outcome,
    Policy,
    Stream,
    confirm_selection,
    discard,
    fatal_unless,
    refuse_unless,
    select_profile,
)

SELECTED = ("minor", "up", "down", "max_payload", "caps", "resume_state")


class Device(Endpoint):
    outgoing, incoming = "up", "down"

    def __init__(self, up: tuple[int, ...] = (20, 60), down: tuple[int, ...] = (20, 60)) -> None:
        self.speaker = "idle"  # idle, playing or tail
        self.previous: tuple[str, int] | None = None
        caps = [*MANDATORY, "silence", "tools", "expressions", "resume", "schedule"]
        self.offer: Message = {"minor": 0, "board": "t25s", "build": "sim", "max_payload": 512}
        self.offer |= {"up": list(up), "down": list(down), "caps": caps}
        super().__init__()

    def check(self) -> None:
        super().check()
        assert not self.streams["up"] or self.speaker == "idle", "HDX-1: capture hears the speaker"

    # Session

    def do_connect(self, resume: bool) -> None:
        refuse_unless(self.state == "closed", "SES-1")
        self.state = "negotiating"
        self.offer.pop("resume", None)
        if resume and self.previous:
            sid, turn = self.previous
            self.offer["resume"] = {"sid": sid, "turn": turn, "jobs": []}
        self._send("hello", **self.offer)

    def _may_start(self, m: Message) -> bool:
        return bool(m["type"] == "hello_ack" or (m["type"] == "error" and m["fatal"]))

    def on_hello_ack(self, m: Message) -> None:
        confirm_selection(self.offer, m)
        self._reset(m["sid"], m["up"], m["down"], tuple(m["caps"]))
        self.state = "open"
        used = {way: self.frame[way] * 1000 // RATE[way] for way in RATE} | {"caps": [*self.caps]}
        self.effects.append({"effect": "open", **{name: m[name] for name in SELECTED}, **used})

    def _end_session(self) -> None:
        if self.sid:
            self.previous = (self.sid, self.settled)
        super()._end_session()

    def _fence(self) -> None:
        super()._fence()
        if self.speaker == "playing":
            self.speaker = "tail"
            self._effect("mute")

    def _acknowledge(self) -> None:
        self.acked = True
        fields = {}
        if self.turn.outputs:
            latest = self.turn.outputs[-1]
            fields = {"playback_stream": latest.id, "played": latest.played}
        self._send_turn("cancelled", **fields)

    # Capture

    def _may_open(self) -> bool:
        return self.state == "open" and not self.active and not self.awaiting

    def do_wake(self, greeting: bool) -> None:
        refuse_unless(self._may_open(), "TRN-2")
        self._open_turn(self.turn.id + 1, "thinking" if greeting else "reserved")
        self.turn.opener, self.turn.reserved = "greeting" if greeting else "answer", not greeting
        self._send_turn("wake_event", source="button", greeting=greeting)

    def do_notify(self, kind: str) -> None:
        refuse_unless(self._may_open(), "TRN-2")
        self._open_turn(self.turn.id + 1, "thinking")
        self.turn.opener = "notice"
        self._send_turn("notify", kind=kind, ref="r1", args={})

    def do_listen(self, mode: str, pre: int, work: int, origin: str = "button") -> None:
        reserved = self.active and self.turn.phase == "reserved"
        refuse_unless(reserved or self._may_open(), "TRN-2")
        refuse_unless(self.speaker == "idle", "HDX-1")
        if not reserved:
            self._open_turn(self.turn.id + 1, "capture")
        self._open_stream("up", self._next_stream("up"))
        self.turn.phase, self.turn.mode, self.turn.pre = "capture", mode, pre
        self.turn.work = work
        fields = {"origin": origin, "mode": mode, "pre_samples": pre}
        self._send_turn("listen_open", stream=self.turn.upload, **fields)

    def _capture(self, work: int) -> Stream:
        stream = self.streams["up"]
        refuse_unless(stream is not None and work == self.turn.work, "FEN-6")
        assert stream is not None
        return stream

    def do_frame(self, valid: int, payload: str, work: int) -> None:
        refuse_unless(not self._capture(work).held, "MED-6")
        self._emit_media("up", valid, payload)

    def do_silence(self, samples: int, work: int) -> None:
        stream = self._capture(work)
        allowed = "silence" in self.caps and not stream.held and stream.position >= self.turn.pre
        refuse_unless(allowed, "MED-7")
        self._send_turn("silence", stream=stream.id, sample=stream.position, samples=samples)
        stream.position += samples

    def do_stop(self, reason: str, work: int) -> None:
        stream = self._capture(work)
        refuse_unless(stream.position >= self.turn.pre, "CLO-1")
        self._close_upload(stream.packets, stream.position)
        fields = {"packets": stream.packets, "samples": stream.position}
        self._send_turn("listen_close", stream=stream.id, reason=reason, **fields)

    def _close_upload(self, packets: int, samples: int) -> None:
        self.turn.phase, self.streams["up"] = "thinking", None
        self._report_boundary(self.turn.upload, (packets, samples))

    def on_listen_close(self, m: Message) -> None:
        self._repeat_close(m)
        early = self.turn.shown in {"capture", "thinking"} and not self.turn.final_text
        fatal_unless(early and (m["reason"], self.turn.mode) != ("endpoint", "manual"), "CLO-2")
        sent = self.turn.capture
        fatal_unless(sent is not None and (m["packets"], m["samples"]) in sent.sent.path, "CLO-2")
        self._withdraw(UPLOAD)
        self.turn.shown = "thinking"
        self._close_upload(m["packets"], m["samples"])

    # Reply

    def on_transcript(self, m: Message) -> None:
        early = self.turn.shown == "capture" and not m["final"]
        ordered = not self.turn.final_text and (early or self.turn.shown == "thinking")
        fatal_unless(ordered and self.turn.upload > 0, "TRN-3")
        fatal_unless(bool(m["text"]) or not m["final"], "TRN-3")
        self.turn.final_text = m["final"]
        self._effect("show", what="transcript")

    def _follow(self, m: Message) -> None:
        turn, kind = self.turn, m["type"]
        if kind == "turn_end":
            turn.shown = "ended"
        elif kind == "listen_close" and turn.shown == "capture":
            turn.shown = "thinking"
        elif kind == "reply_begin" and turn.shown == "thinking" and m["kind"] in turn.replies():
            turn.shown, turn.kind = "reply", m["kind"]

    def on_reply_begin(self, m: Message) -> None:
        legal = self.turn.shown == "thinking" and m["kind"] in self.turn.replies()
        fatal_unless(legal, "TRN-3")
        self._enter("reply")
        self.turn.kind = m["kind"]
        self._effect("show", what="thinking")

    def on_media_begin(self, m: Message) -> None:
        fatal_unless(m["turn"] <= self.known_turn, "IDS-1")
        due = self.turn.admits(m["role"], self.turn.shown)
        if not self._is_active(m["turn"]):
            fatal_unless(due, "FEN-5")
            self._retire_open("down", m["turn"], m["stream"])
        fatal_unless(due, "TRN-4")
        fatal_unless(m["stream"] == self._next_stream("down"), "IDS-2")
        self._open_stream("down", m["stream"])
        self._enter("playing")
        self.turn.outputs[-1].role = m["role"]

    def on_cue(self, m: Message) -> None:
        stream = self._lookup("down", m["stream"])
        fatal_unless(not stream.ended, "TRN-4")
        if m["sample"] < stream.played:
            discard("TRN-4")
        self._effect("show", what="cue")

    def on_media_end(self, m: Message) -> None:
        stream = self._lookup("down", m["stream"])
        fatal_unless(self.turn.shown == "playing", "TRN-4")
        self._commit_end(stream, m)
        self._enter("draining")

    def do_render(self, sid: str, turn: int, stream: int, report: bool = True) -> None:
        """The output callback consumes up to one frame. Not every frame is worth a report."""
        live = self._stream_callback("down", sid, turn, stream)
        samples = min(live.frame, live.position - live.played)
        refuse_unless(samples > 0 or live.ended, "MED-9")
        if samples:
            self.speaker = "playing"
            self._effect("play", stream=stream, samples=samples)
        live.played += samples
        drained = live.ended and live.played == live.position
        if not report and not drained:
            return
        queued = (live.position - live.played) * 1000 // RATE["down"]
        fields = {"accepted": live.packets, "played": live.played, "queued_ms": queued}
        self._send_turn("playout", stream=stream, underruns=0, drained=drained, **fields)
        if drained:
            self.streams["down"], self.turn.phase = None, "reply"
            self.speaker = "tail" if self.speaker == "playing" else self.speaker

    def do_tail_clear(self) -> None:
        refuse_unless(self.speaker == "tail", "HDX-1")
        self.speaker = "idle"

    def on_turn_end(self, m: Message) -> None:
        fatal_unless(self.turn.allows(m["outcome"], m["next"], self.turn.shown), "TRN-5")
        self._fence()
        self._enter("ended")

    def on_call(self, m: Message) -> None:
        self._effect("execute", id=m["id"])


class Scope(NamedTuple):
    """What admission resolved. A record is valid for exactly this combination."""

    principal: str = ""
    device: str = ""
    household: str = ""


@dataclass(frozen=True)
class Record:
    """What survives a session: settled turns only, never media, text in flight or effects."""

    scope: Scope
    settled: int
    ended_ms: int
    inherited: tuple[tuple[str, int], ...]


class Server(Endpoint):
    outgoing, incoming = "down", "up"

    def __init__(self, policy: Policy | None = None) -> None:
        self.policy = policy or Policy()
        self.scope = Scope()
        self.sessions = 0
        self.records: dict[str, Record] = {}
        self.unconfirmed: tuple[str, ...] = ()  # Records to delete once this socket confirms.
        self.uptime = 0
        self.closed = 0  # Latest turn whose end the socket took, so D can have settled it.
        self.context: tuple[tuple[str, int], ...] = ()
        super().__init__()

    # Session

    def do_admit(self, scope: Scope) -> None:
        """Admission already authenticated the principal. A replacement fences the old socket."""
        self._close_socket()
        old = {sid: r.scope for sid, r in self.records.items()}
        self._forget([s for s, o in old.items() if o.principal == scope.principal and o != scope])
        self.state, self.scope, self.unconfirmed = "negotiating", scope, ()

    def _close_socket(self) -> None:
        if self.state != "closed":
            self._end_session()
            self.effects.append({"effect": "close", "code": "policy", "close": 1008})

    def _forget(self, sids: Iterable[str]) -> None:
        for sid in sids:
            self.records.pop(sid, None)

    def _may_start(self, m: Message) -> bool:
        return bool(m["type"] == "hello")

    def _commit(self, m: Message) -> None:
        super()._commit(m)
        if m["type"] in {"turn_end", "cancel", "cancelled"}:
            self.closed = m["turn"]

    def _receive(self, m: Message) -> None:
        pending = self.unconfirmed
        super()._receive(m)
        # A device that refuses the acknowledgement answers with a fatal error.
        if m["type"] != "hello" and not (m["type"] == "error" and m["fatal"]):
            self._forget(pending)
            self.unconfirmed = ()

    def _correlate(self, m: Message) -> None:
        super()._correlate(m)
        if m["type"] == "timing":
            unknown = self._is_active(m["turn"]) or self._waits("turn_end", "cancel")
            fatal_unless(m["turn"] < self.turn.id or self.acked or not unknown, "SES-4")
        if m["type"] == "health":
            fatal_unless(m["uptime_ms"] >= self.uptime, "SES-4")
            self.uptime = m["uptime_ms"]

    def on_hello(self, m: Message) -> None:
        chosen, self.uptime = select_profile(m, self.policy), 0
        state, self.context = self._resume(m.get("resume"), "resume" in chosen["caps"])
        self.sessions += 1
        if m.get("resume", {}).get("sid") == f"s{self.sessions}":
            self.sessions += 1  # NEG-5, for example after a restart.
        self._reset(f"s{self.sessions}", chosen["up"], chosen["down"], tuple(chosen["caps"]))
        self.state, self.closed = "open", 0
        self._send("hello_ack", sid=self.sid, resume_state=state, utc_ms=0, **chosen)
        self.effects.append({"effect": "context", "turns": self.context})

    def _resume(
        self, offer: Message | None, selected: bool
    ) -> tuple[str, tuple[tuple[str, int], ...]]:
        if offer is None or not selected:
            return "fresh", ()
        record = self.records.get(offer["sid"])
        if (
            record is None
            or record.scope != self.scope
            or self.now_ms - record.ended_ms > RESUME_WINDOW_MS
            or offer["turn"] > record.settled
        ):
            return "expired", ()
        self.unconfirmed = tuple(s for s, old in self.records.items() if old.scope == self.scope)
        return "context", (
            *record.inherited,
            *((offer["sid"], turn) for turn in range(1, offer["turn"] + 1)),
        )

    def _end_session(self) -> None:
        if self.sid:
            record = Record(self.scope, self.closed, self.now_ms, self.context)
            self.records[self.sid] = record
        super()._end_session()

    def do_revoke(self, principal: str) -> None:
        """The principal was revoked, or now resolves to another device or household."""
        if self.scope.principal == principal:
            self._close_socket()
        self._forget([sid for sid, r in self.records.items() if r.scope.principal == principal])

    # Capture

    def _accept_turn(self, turn: int, phase: str) -> None:
        fatal_unless(turn == self.turn.id + 1, "IDS-1")
        settled = not self.active and not self.awaiting
        fatal_unless(settled and not self._waits("turn_end", "cancelled"), "TRN-2")
        self._open_turn(turn, phase)

    def on_wake_event(self, m: Message) -> None:
        self._accept_turn(m["turn"], "thinking" if m["greeting"] else "reserved")
        self.turn.opener = "greeting" if m["greeting"] else "answer"

    def on_notify(self, m: Message) -> None:
        self._accept_turn(m["turn"], "thinking")
        self.turn.opener = "notice"

    def on_listen_open(self, m: Message) -> None:
        turn, stream = m["turn"], m["stream"]
        if turn <= self.turn.id and not self._is_active(turn):
            self._retire_open("up", turn, stream)
        fatal_unless(stream == self._next_stream("up"), "IDS-2")
        if self._is_active(turn):
            fatal_unless(self.turn.shown == "reserved", "TRN-3")
        else:
            self._accept_turn(turn, "capture")
        self._open_stream("up", stream)
        self._enter("capture")
        self.turn.mode, self.turn.pre = m["mode"], m["pre_samples"]

    def _heard(self, stream: Stream, samples: int) -> None:
        self._effect("hear", stream=stream.id, samples=samples)

    def on_silence(self, m: Message) -> None:
        stream = self._lookup("up", m["stream"])
        limit = 300 * RATE["up"] // 1000
        whole = m["samples"] in range(stream.frame, limit + 1, stream.frame)
        fatal_unless(whole and m["sample"] >= self.turn.pre and not stream.held, "MED-7")
        if m["sample"] != stream.position or stream.position + m["samples"] > U32_MAX:
            raise Outcome("cancel_turn", "MED-4", "media_gap")
        stream.position += m["samples"]
        self._heard(stream, m["samples"])

    def _hint(self, m: Message) -> None:
        self._lookup("up", m["stream"])

    on_speech_start = on_speech_progress = on_speech_end = _hint

    def on_listen_close(self, m: Message) -> None:
        self._repeat_close(m)
        fatal_unless(m["samples"] >= self.turn.pre, "CLO-1")
        stream, accepted = self.streams["up"], self.turn.capture
        assert accepted is not None
        if stream is None:
            silence = "silence" in self.caps
            counts = m["packets"], m["samples"]
            fatal_unless(accepted.extends_to(*counts, self.turn.pre, silence), "CLO-3")
            discard("CLO-3")
        self._commit_end(stream, m)
        self._enter("thinking")
        self.streams["up"] = None

    # Callbacks. Each one names the session, the turn and any stream it was started for.

    def do_endpoint(self, sid: str, turn: int, stream: int, reason: str) -> None:
        live = self._stream_callback("up", sid, turn, stream)
        refuse_unless((reason, self.turn.mode) != ("endpoint", "manual"), "CLO-2")
        self.turn.phase, self.streams["up"] = "thinking", None
        fields = {"packets": live.packets - live.held, "samples": live.position}
        self._report_boundary(stream, (fields["packets"], fields["samples"]))
        self._send_turn("listen_close", stream=stream, reason=reason, **fields)

    def do_text(self, sid: str, turn: int, final: bool) -> None:
        self._callback(sid, turn)
        ready = self.turn.phase == "thinking" or (self.turn.phase == "capture" and not final)
        refuse_unless(ready and self.turn.upload > 0 and not self.turn.final_text, "TRN-3")
        self.turn.final_text = final
        self._send_turn("transcript", text="szia", final=final)

    def do_reply(self, sid: str, turn: int, kind: str) -> None:
        self._callback(sid, turn)
        legal = self.turn.phase == "thinking" and kind in self.turn.replies()
        refuse_unless(legal, "TRN-3")
        self.turn.phase, self.turn.kind = "reply", kind
        self._send_turn("reply_begin", kind=kind)

    def do_begin(self, sid: str, turn: int, role: str) -> None:
        self._callback(sid, turn)
        refuse_unless(self.turn.admits(role, self.turn.phase), "TRN-4")
        self._open_stream("down", self._next_stream("down"))
        self.turn.phase, self.turn.outputs[-1].role = "playing", role
        self._send_turn("media_begin", stream=self.opened["down"], role=role)

    def _playing(self, sid: str, turn: int, stream: int) -> Stream:
        live = self._stream_callback("down", sid, turn, stream)
        refuse_unless(not live.ended, "TRN-4")
        return live

    def do_pcm(self, sid: str, turn: int, stream: int, valid: int, payload: str) -> None:
        refuse_unless(not self._playing(sid, turn, stream).held, "MED-6")
        self._emit_media("down", valid, payload)

    def do_cue(self, sid: str, turn: int, stream: int) -> None:
        live = self._playing(sid, turn, stream)
        self._send_turn("cue", stream=live.id, sample=live.position, emotion="happy")

    def do_finish(self, sid: str, turn: int, stream: int) -> None:
        live = self._playing(sid, turn, stream)
        live.ended, self.turn.phase = True, "draining"
        fields = {"packets": live.packets, "samples": live.position}
        self._send_turn("media_end", stream=live.id, **fields)

    def on_playout(self, m: Message) -> None:
        stream = self._lookup("down", m["stream"])
        accepted, played, sent = m["accepted"], m["played"], stream.sent
        forward = (stream.reported or 0) <= accepted <= sent.packets
        forward = forward and stream.played <= played <= sent.playable(accepted, stream.frame)
        fatal_unless(forward and m["underruns"] >= stream.underruns, "MED-9")
        waiting = accepted * stream.frame - played
        fatal_unless(m["queued_ms"] <= waiting * 1000 // RATE["down"], "MED-9")
        complete = (accepted, played, m["queued_ms"]) == (sent.packets, sent.position, 0)
        fatal_unless(not m["drained"] or (sent.ended and complete), "MED-9")
        stream.reported, stream.played, stream.underruns = accepted, played, m["underruns"]
        if m["drained"]:
            self._enter("reply")
            self.streams["down"] = None

    def _check_report(self, m: Message) -> None:
        opened = self.turn.outputs
        # Only a device that had cancelled too can have missed the latest open.
        if self.acked and opened and opened[-1].reported is None:
            opened = opened if opened[-1].id == m.get("playback_stream") else opened[:-1]
        if not opened:
            fatal_unless("playback_stream" not in m, "FEN-3")
            return
        latest, played, sent = opened[-1], m.get("played", -1), opened[-1].sent
        named = m.get("playback_stream") == latest.id
        within = latest.played <= played <= sent.playable(sent.packets, latest.frame)
        fatal_unless(named and within, "FEN-3")

    def do_tool(self, sid: str, turn: int, call: str) -> None:
        self._callback(sid, turn)
        refuse_unless("tools" in self.caps, "ENV-5")
        self._send_turn("call", id=call, name="status", args={}, ttl_ms=1000)

    def do_complete(self, sid: str, turn: int, outcome: str, following: str = "idle") -> None:
        self._callback(sid, turn)
        refuse_unless(self.turn.allows(outcome, following, self.turn.phase), "TRN-5")
        waiting, self.queue = self.queue, []
        self._fence()
        self.queue = waiting  # `turn_end` waits behind the rest of its turn.
        self._send_turn("turn_end", outcome=outcome, next=following)
