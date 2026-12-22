"""Random sessions against the PR-005 server model. Mirror compares after every step."""

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, precondition, rule

from mikrobi.adapters.v1.media.streams import Streams
from tests.pr_005.model import MANDATORY, Do, Message, Receive, Step
from tests.pr_005.wire import well_formed
from tests.sv_020.owner import Mirror

LONG = b"\0" * 512  # With its TOC byte one over the cap.
TOC = {20: b"\x48", 40: b"\x50", 60: b"\x58"}  # SILK wideband, one frame.
DOWN = {20: "d8", 40: "d9", 60: "db03"}
FRAMES = st.sampled_from([20, 40, 60])
FLAWS = ("old", "future", "parity", "gap", "stale", "early", "late", "stereo", "long", "empty")
# Two flaws in one packet show which check comes first (MED-2).
FLAWED = [(a,) for a in FLAWS] + [("old", "stereo"), ("stereo", "gap"), ("future", "empty")]


def mostly[T](usual: T, *odd: T) -> st.SearchStrategy[T]:
    """Illegal input ends a session, so keep it rare enough for deep walks."""
    return st.sampled_from([usual] * 5 * len(odd) + list(odd))


def packet(stream: int, seq: int, sample: int, final: bool, payload: bytes) -> bytes:
    fields = b"".join((n % 2**32).to_bytes(4) for n in (stream, seq, sample))
    return bytes((1, final, 0, 0)) + fields + payload


STRAY = mostly(0, 1, 2, -1, -2)  # Offset from the live stream ID.


class Walk(RuleBasedStateMachine):
    @initialize(up=FRAMES, down=FRAMES, silence=st.booleans())
    def connect(self, up: int, down: int, silence: bool) -> None:
        self.up, self.down, self.silent = up, down, silence
        self.last = b""
        self.owner = Mirror()
        self.owner.inspect = lambda m: well_formed(bytes.fromhex(m["payload"]), up)
        caps = (*MANDATORY, "silence") if silence else MANDATORY
        self.owner._reset("s1", up, down, caps)
        self.owner.state = "open"
        self.owner.attach(Streams(up, down, silence=silence))

    def receive(self, kind: str, /, **fields: object) -> Step:
        step = self.owner.step(Receive({"type": kind, **fields}))
        if self.owner.state == "closed":
            assert self.owner.subject.receive(self.last) is None
            self.connect(self.up, self.down, self.silent)
        return step

    def act(self, action: str, /, **args: object) -> None:
        self.owner.step(Do(action, args))

    @property
    def tag(self) -> Message:
        return {"sid": "s1", "turn": self.owner.turn.id}

    def capturing(self) -> bool:
        return self.owner.streams["up"] is not None

    def uploaded(self) -> bool:
        return self.owner.turn.upload > 0

    def playing(self) -> bool:
        return self.owner.streams["down"] is not None

    # Turns, as SV-021 will drive them

    @precondition(lambda self: not self.owner.active and not self.owner.awaiting)
    @rule(greeting=st.booleans())
    def wake(self, greeting: bool) -> None:
        self.receive("wake_event", turn=self.owner.turn.id + 1, greeting=greeting)

    def may_listen(self) -> bool:
        reserved = self.owner.turn.shown == "reserved"
        return reserved or not (self.owner.active or self.owner.awaiting)

    @precondition(may_listen)
    @rule(
        off=mostly(0, 2, -2),
        pre=st.sampled_from([0, 0, 320, 500, 960]),
        manual=st.booleans(),
    )
    def listen(self, off: int, pre: int, manual: bool) -> None:
        """Opens a turn, continues a reserved one or crosses a cancel (FEN-5)."""
        turn, reserved = self.owner.turn, self.owner.turn.shown == "reserved"
        self.receive(
            "listen_open",
            turn=turn.id if reserved else turn.id + 1,
            stream=self.owner._next_stream("up") + off,
            mode="manual" if manual else "auto",
            pre_samples=pre,
        )

    @precondition(lambda self: self.owner.active)
    @rule(now=mostly(False, True), crossing=st.booleans())
    def cancel(self, now: bool, crossing: bool) -> None:
        if now or (crossing and self.owner.turn.shown == "reserved"):
            self.act("cancel", reason="timeout")

    @precondition(lambda self: self.owner.turn.id > 0 and self.owner.turn.shown != "ended")
    @rule(now=mostly(False, True))
    def peer_cancel(self, now: bool) -> None:
        if now or self.owner.awaiting:
            self.receive("cancel", turn=self.owner.turn.id, reason="button")

    @precondition(lambda self: self.owner.awaiting and not self.owner.blocked)
    @rule(off=mostly(0, 1, -1), previous=st.booleans())
    def cancelled(self, off: int, previous: bool) -> None:
        outputs = self.owner.turn.outputs
        named = outputs[-2:][0 if previous else -1] if outputs else None
        report = {}
        if named:
            report = {"playback_stream": named.id, "played": max(0, named.played + off)}
        self.receive("cancelled", turn=self.owner.turn.id, **report)

    @precondition(lambda self: self.owner.blocked or self.capturing() or self.playing())
    @rule(blocked=mostly(False, True))
    def socket(self, blocked: bool) -> None:
        self.act("block" if blocked else "unblock")

    # Upload

    @precondition(capturing)
    @rule(frames=st.integers(1, 4))
    def speech(self, frames: int) -> None:
        for _ in range(frames):
            if self.capturing():
                self.media((), final=False)

    @precondition(lambda self: self.owner.opened["up"] > 0)
    @rule(flaws=mostly((), *FLAWED), final=st.booleans())
    def media(self, flaws: tuple[str, ...], final: bool) -> None:
        live = self.owner.streams["up"]
        stream = self.owner.opened["up"]
        seq, sample = (live.packets, live.position) if live else (0, 0)
        body = TOC[self.up] + b"ab"
        for flaw in flaws:
            match flaw:
                case "old" | "future" | "parity":
                    stream += {"old": -2, "future": 2, "parity": 1}[flaw]
                case "gap" | "stale":
                    seq += 1 if flaw == "gap" else -1
                case "early" | "late":
                    sample += 320 if flaw == "late" else -1
                case _:
                    body = {"stereo": b"\x4c", "long": TOC[self.up] + LONG, "empty": b""}[flaw]
        self.send(packet(stream, seq, sample, final, body))

    @precondition(lambda self: self.last)
    @rule()
    def repeat(self) -> None:
        self.send(self.last)

    def send(self, raw: bytes) -> None:
        self.last = raw
        got = self.owner.media(raw)
        if len(raw) > 16 + 512:
            assert got["code"] == "too_large"
            self.connect(self.up, self.down, self.silent)
            return
        stream, seq, sample = (int.from_bytes(raw[at : at + 4]) for at in (4, 8, 12))
        fields: Message = {"stream": stream, "seq": seq, "sample": sample, "final": raw[1] == 1}
        step = self.receive("media", **fields, payload=raw[16:].hex(), samples=16 * self.up)
        verdict = "fatal" if got["result"] == "close" else got["result"]
        assert (verdict, got.get("code", got.get("reason", ""))) == (step.verdict, step.code)

    @precondition(lambda self: self.capturing() and self.silent)
    @rule(
        off=mostly(0, 1, 320),
        frames=st.integers(1, 5),
        partial=mostly(0, 1),
        other=STRAY,
    )
    def silence(self, off: int, frames: int, partial: int, other: int) -> None:
        live = self.owner.streams["up"]
        assert live
        self.receive(
            "silence",
            turn=self.owner.turn.id,
            stream=max(0, live.id + other),
            sample=live.position + off,
            samples=frames * 16 * self.up + partial,
        )

    @precondition(lambda self: self.owner.turn.id > 0)
    @rule(
        more=mostly((0, 0), (1, 1), (0, 1), (2, 1), (1, 3), (-1, -1)),
        short=st.sampled_from([0, 1, 319]),
        reason=mostly("stop", "limit"),
        other=STRAY,
        now=mostly(False, True),
    )
    def close(self, more: tuple[int, int], short: int, reason: str, other: int, now: bool) -> None:
        """Without an upload in the turn, name the newest one of the session."""
        capture = self.owner.turn.capture
        if capture is None and not now:
            return  # Always fatal in an active turn, so keep it rare.
        packets, position, frame = 0, 0, 320
        if capture:
            packets, position, frame = capture.packets, capture.position, capture.frame
            if not capture.held and more == (0, 0):
                short = 0
        self.receive(
            "listen_close",
            turn=self.owner.turn.id,
            stream=max(1, self.owner.opened["up"] + other),
            reason=reason,
            packets=max(0, packets + more[0]),
            samples=max(0, position + more[1] * frame + short),
        )

    @precondition(uploaded)
    @rule(reason=st.sampled_from(["endpoint", "timeout"]), late=mostly(False, True))
    def endpoint(self, reason: str, late: bool) -> None:
        stream = self.owner.turn.upload - 2 * late
        self.act("endpoint", **self.tag, stream=stream, reason=reason)

    # Playback

    @precondition(lambda self: self.owner.turn.phase in {"thinking", "reply"})
    @rule(role=st.sampled_from(["filler", "answer", "greeting"]))
    def begin(self, role: str) -> None:
        kind = "greeting" if self.owner.turn.opener == "greeting" else "answer"
        self.act("reply", **self.tag, kind=kind)
        self.act("begin", **self.tag, role=role)

    @precondition(playing)
    @rule(frames=st.integers(1, 3), padded=st.booleans(), last=st.booleans())
    def speak(self, frames: int, padded: bool, last: bool) -> None:
        stream = self.owner.opened["down"]
        for left in reversed(range(frames)):
            valid = 5 if padded and not left else 24 * self.down
            payload = DOWN[self.down]
            self.act("pcm", **self.tag, stream=stream, valid=valid, payload=payload)
        if last:
            self.finish()

    @precondition(playing)
    @rule()
    def finish(self) -> None:
        self.act("finish", **self.tag, stream=self.owner.opened["down"])

    @precondition(playing)
    @rule(
        accepted=mostly(0, 1, -1),
        played=mostly(0, 1, -1, -480),
        queued=mostly(0, 1, 20),
        drained=st.booleans(),
        other=STRAY,
    )
    def playout(self, accepted: int, played: int, queued: int, drained: bool, other: int) -> None:
        live = self.owner.streams["down"]
        assert live
        self.receive(
            "playout",
            turn=self.owner.turn.id,
            stream=max(0, live.id + other),
            accepted=max(0, live.sent.packets + accepted),
            played=max(0, live.sent.position + played),
            queued_ms=queued,
            underruns=live.underruns,
            drained=drained,
        )

    @precondition(lambda self: self.owner.turn.phase in {"thinking", "reply"})
    @rule(now=mostly(False, True))
    def complete(self, now: bool) -> None:
        if now:
            self.act("complete", **self.tag, outcome="failed")


TestWalk = Walk.TestCase
TestWalk.settings = settings(max_examples=200, stateful_step_count=40)
