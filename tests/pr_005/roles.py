"""Device and server halves of the reference model."""

from dataclasses import dataclass

from tests.pr_005.model import (
    MANDATORY,
    RATE,
    RESUME_WINDOW_MS,
    U32_MAX,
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


class Device(Endpoint):
    outgoing, incoming = "up", "down"

    def __init__(self, up: tuple[int, ...] = (20, 60), down: tuple[int, ...] = (20, 60)) -> None:
        self.speaker = "idle"  # idle, playing or tail
        self.previous: tuple[str, int] | None = None
        caps = [*MANDATORY, "silence", "tools", "expressions", "resume"]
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

    def on_hello_ack(self, m: Message) -> None:
        confirm_selection(self.offer, m)
        self._reset(m["sid"], m["up"], m["down"], tuple(m["caps"]))
        self.state = "open"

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
        playback = self.turn.playback
        fields = {"playback_stream": playback[0], "played": playback[1]} if playback else {}
        self._send_turn("cancelled", **fields)

    # Capture

    def _may_open(self) -> bool:
        return self.state == "open" and not self.active and not self.awaiting

    def do_wake(self, greeting: bool) -> None:
        refuse_unless(self._may_open(), "TRN-2")
        self._open_turn(self.turn.id + 1, "thinking" if greeting else "reserved")
        self._send_turn("wake_event", source="button", greeting=greeting)

    def do_listen(self, mode: str, pre: int) -> None:
        reserved = self.active and self.turn.phase == "reserved"
        refuse_unless(reserved or self._may_open(), "TRN-2")
        refuse_unless(self.speaker == "idle", "HDX-1")
        if not reserved:
            self._open_turn(self.turn.id + 1, "capture")
        self._open_stream("up", self._next_stream("up"))
        self.turn.phase, self.turn.mode, self.turn.pre = "capture", mode, pre
        self.turn.upload = self.opened["up"]
        fields = {"origin": "button", "mode": mode, "pre_samples": pre}
        self._send_turn("listen_open", stream=self.turn.upload, **fields)

    def _capture(self) -> Stream:
        stream = self.streams["up"]
        refuse_unless(stream is not None, "CLO-1")
        assert stream is not None
        return stream

    def do_frame(self, valid: int, payload: str) -> None:
        refuse_unless(not self._capture().held, "MED-6")
        self._emit_media("up", valid, payload)

    def do_silence(self, samples: int) -> None:
        stream = self._capture()
        allowed = "silence" in self.caps and not stream.held and stream.position >= self.turn.pre
        refuse_unless(allowed, "MED-7")
        self._send_turn("silence", stream=stream.id, sample=stream.position, samples=samples)
        stream.position += samples

    def do_stop(self, reason: str) -> None:
        stream = self._capture()
        refuse_unless(stream.position >= self.turn.pre, "CLO-1")
        self._close_upload()
        fields = {"packets": stream.packets, "samples": stream.position}
        self._send_turn("listen_close", stream=stream.id, reason=reason, **fields)

    def _close_upload(self) -> None:
        stream = self._capture()
        self.turn.submitted = stream.packets, stream.position
        self.turn.phase, self.streams["up"] = "thinking", None

    def on_listen_close(self, m: Message) -> None:
        self._repeat_close(m)
        fatal_unless(self.turn.phase in {"capture", "thinking"}, "CLO-2")
        if self.turn.phase == "capture":
            self._close_upload()
        packets, samples = self.turn.submitted
        within = m["packets"] <= packets and m["samples"] <= samples
        fatal_unless(within and (m["reason"], self.turn.mode) != ("endpoint", "manual"), "CLO-2")

    # Reply

    def on_transcript(self, m: Message) -> None:
        early = self.turn.phase == "capture" and not m["final"]
        ordered = self.turn.upload and not self.turn.final_text
        fatal_unless(bool(ordered and (early or self.turn.phase == "thinking")), "TRN-3")
        self.turn.final_text = m["final"]
        self._effect("show", what="transcript")

    def on_reply_begin(self, _m: Message) -> None:
        fatal_unless(self.turn.phase == "thinking", "TRN-3")
        self.turn.phase = "reply"
        self._effect("show", what="thinking")

    def on_media_begin(self, m: Message) -> None:
        if not self._is_active(m["turn"]):
            self._retire_open("down", m["stream"])
        fatal_unless(self.turn.phase == "reply", "TRN-4")
        fatal_unless(m["stream"] == self._next_stream("down"), "IDS-2")
        self._open_stream("down", m["stream"])
        self.turn.phase, self.turn.playback = "playing", (m["stream"], 0)

    def on_cue(self, m: Message) -> None:
        if m["sample"] < self._lookup("down", m["stream"]).played:
            discard("TRN-4")
        self._effect("show", what="cue")

    def on_media_end(self, m: Message) -> None:
        stream = self._lookup("down", m["stream"])
        fatal_unless(self.turn.phase == "playing", "TRN-4")
        self._commit_end(stream, m)
        self.turn.phase = "draining"

    def do_render(self, sid: str, turn: int, stream: int) -> None:
        """The output callback consumes up to one frame and reports progress."""
        live = self.streams["down"]
        owned = sid == self.sid and self._is_active(turn) and live and live.id == stream
        refuse_unless(bool(owned), "FEN-6")
        assert live is not None
        samples = min(live.frame, live.position - live.played)
        refuse_unless(samples > 0 or live.ended, "MED-9")
        if samples:
            self.speaker = "playing"
            self._effect("play", stream=stream, samples=samples)
        live.played += samples
        self.turn.playback = (stream, live.played)
        drained = live.ended and live.played == live.position
        queued = (live.position - live.played) * 1000 // RATE["down"]
        fields = {"accepted": live.packets, "played": live.played, "queued_ms": queued}
        self._send_turn("playout", stream=stream, underruns=0, drained=drained, **fields)
        if drained:
            self.streams["down"], self.turn.phase = None, "reply"
            self.speaker = "tail" if self.speaker == "playing" else self.speaker

    def do_tail_clear(self) -> None:
        refuse_unless(self.speaker == "tail", "HDX-1")
        self.speaker = "idle"

    def on_turn_end(self, _m: Message) -> None:
        fatal_unless(self.turn.phase in {"thinking", "reply"}, "TRN-5")
        self._fence()

    def on_call(self, m: Message) -> None:
        self._effect("execute", id=m["id"])


@dataclass(frozen=True)
class Record:
    """What survives a session: settled turns only, never media, text in flight or effects."""

    principal: str
    settled: int
    ended_ms: int
    inherited: tuple[tuple[str, int], ...]


class Server(Endpoint):
    outgoing, incoming = "down", "up"

    def __init__(self, policy: Policy | None = None) -> None:
        self.policy = policy or Policy()
        self.principal = ""
        self.sessions = 0
        self.records: dict[str, Record] = {}
        self.context: tuple[tuple[str, int], ...] = ()
        super().__init__()

    # Session

    def do_admit(self, principal: str) -> None:
        """Admission already authenticated the principal. A replacement fences the old socket."""
        self._end_session()
        self.state, self.principal = "negotiating", principal

    def on_hello(self, m: Message) -> None:
        chosen = select_profile(m, self.policy)
        state, self.context = self._resume(m.get("resume"), "resume" in chosen["caps"])
        self.sessions += 1
        self._reset(f"s{self.sessions}", chosen["up"], chosen["down"], tuple(chosen["caps"]))
        self.state = "open"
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
            or record.principal != self.principal
            or self.now_ms - record.ended_ms > RESUME_WINDOW_MS
            or offer["turn"] > record.settled
        ):
            return "expired", ()
        del self.records[offer["sid"]]
        return "context", (
            *record.inherited,
            *((offer["sid"], turn) for turn in range(1, offer["turn"] + 1)),
        )

    def _end_session(self) -> None:
        if self.sid:
            settled = self.turn.id - self.active
            record = Record(self.principal, settled, self.now_ms, self.context)
            self.records[self.sid] = record
        super()._end_session()

    def do_revoke(self) -> None:
        self._end_session()
        kept = {sid: r for sid, r in self.records.items() if r.principal != self.principal}
        self.records = kept

    # Capture

    def _accept_turn(self, turn: int, phase: str) -> None:
        fatal_unless(turn == self.turn.id + 1, "IDS-1")
        fatal_unless(not self.active and not self.awaiting, "TRN-2")
        self._open_turn(turn, phase)

    def on_wake_event(self, m: Message) -> None:
        self._accept_turn(m["turn"], "thinking" if m["greeting"] else "reserved")

    def on_notify(self, m: Message) -> None:
        self._accept_turn(m["turn"], "thinking")

    def on_listen_open(self, m: Message) -> None:
        turn, stream = m["turn"], m["stream"]
        if turn <= self.turn.id and not self._is_active(turn):
            self._retire_open("up", stream)
        fatal_unless(stream == self._next_stream("up"), "IDS-2")
        if self._is_active(turn):
            fatal_unless(self.turn.phase == "reserved", "TRN-3")
        else:
            self._accept_turn(turn, "capture")
        self._open_stream("up", stream)
        self.turn.phase, self.turn.upload = "capture", stream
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
        stream = self.streams["up"]
        if stream is None:
            discard("CLO-3")
        fatal_unless(m["samples"] >= self.turn.pre, "CLO-1")
        self._commit_end(stream, m)
        self.turn.phase, self.streams["up"] = "thinking", None

    # Reply callbacks. Each one names the session and turn it was started for.

    def _callback(self, sid: str, turn: int) -> None:
        live = self.state == "open" and sid == self.sid and self._is_active(turn)
        refuse_unless(live, "FEN-6")

    def do_endpoint(self, sid: str, turn: int, reason: str) -> None:
        self._callback(sid, turn)
        stream = self.streams["up"]
        manual = (reason, self.turn.mode) == ("endpoint", "manual")
        refuse_unless(stream is not None and not manual, "CLO-2")
        assert stream is not None
        self.turn.phase, self.streams["up"] = "thinking", None
        fields = {"packets": stream.packets - stream.held, "samples": stream.position}
        self._send_turn("listen_close", stream=stream.id, reason=reason, **fields)

    def do_text(self, sid: str, turn: int, final: bool) -> None:
        self._callback(sid, turn)
        ready = self.turn.phase == "thinking" or (self.turn.phase == "capture" and not final)
        refuse_unless(ready and self.turn.upload > 0 and not self.turn.final_text, "TRN-3")
        self.turn.final_text = final
        self._send_turn("transcript", text="szia", final=final)

    def do_reply(self, sid: str, turn: int, kind: str) -> None:
        self._callback(sid, turn)
        refuse_unless(self.turn.phase == "thinking", "TRN-3")
        self.turn.phase = "reply"
        self._send_turn("reply_begin", kind=kind)

    def do_begin(self, sid: str, turn: int, role: str) -> None:
        self._callback(sid, turn)
        refuse_unless(self.turn.phase == "reply", "TRN-4")
        self._open_stream("down", self._next_stream("down"))
        self.turn.phase = "playing"
        self._send_turn("media_begin", stream=self.opened["down"], role=role)

    def _playing(self, sid: str, turn: int) -> Stream:
        self._callback(sid, turn)
        stream = self.streams["down"]
        refuse_unless(stream is not None and not stream.ended, "TRN-4")
        assert stream is not None
        return stream

    def do_pcm(self, sid: str, turn: int, valid: int, payload: str) -> None:
        refuse_unless(not self._playing(sid, turn).held, "MED-6")
        self._emit_media("down", valid, payload)

    def do_cue(self, sid: str, turn: int) -> None:
        stream = self._playing(sid, turn)
        self._send_turn("cue", stream=stream.id, sample=stream.position, emotion="happy")

    def do_finish(self, sid: str, turn: int) -> None:
        stream = self._playing(sid, turn)
        stream.ended, self.turn.phase = True, "draining"
        fields = {"packets": stream.packets, "samples": stream.position}
        self._send_turn("media_end", stream=stream.id, **fields)

    def on_playout(self, m: Message) -> None:
        stream = self._lookup("down", m["stream"])
        forward = stream.reported <= m["accepted"] <= stream.packets
        forward = forward and stream.played <= m["played"] <= stream.position
        complete = (m["accepted"], m["played"]) == (stream.packets, stream.position)
        fatal_unless(forward and (not m["drained"] or stream.ended and complete), "MED-9")
        stream.reported, stream.played = m["accepted"], m["played"]
        self.turn.playback = (stream.id, stream.played)
        if m["drained"]:
            self.turn.spoke = self.turn.spoke or stream.played > 0
            self.streams["down"], self.turn.phase = None, "reply"

    def do_tool(self, sid: str, turn: int, call: str) -> None:
        self._callback(sid, turn)
        refuse_unless("tools" in self.caps, "ENV-5")
        self._send_turn("call", id=call, name="status", args={}, ttl_ms=1000)

    def do_complete(self, sid: str, turn: int, outcome: str) -> None:
        self._callback(sid, turn)
        refuse_unless(self.turn.phase in {"thinking", "reply"}, "TRN-5")
        refuse_unless(self.turn.spoke or outcome != "ok", "TRN-5")
        self._fence()
        self._send_turn("turn_end", outcome=outcome, next="idle")
