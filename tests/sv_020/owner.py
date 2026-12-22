"""The PR-005 server model owns the turns here. Streams runs beside it and must agree.

SV-021 will take the model's place. Until then this shows what an owner forwards and
when: a control of the active turn, a commit once the socket takes the message and a
fence as soon as the turn is over.
"""

from collections.abc import Callable
from typing import Any

from mikrobi.adapters.v1.media.streams import Streams
from mikrobi.adapters.v1.media.tracks import End, Frame, Playback
from mikrobi.adapters.v1.media.wire import Header, MediaError, MediaGap
from mikrobi.media.input.stream import Audio
from tests.pr_005.model import Event, Message, Receive, Step
from tests.pr_005.roles import Server

FORWARDED = {"silence", "listen_close", "playout"}


def seeded(given: Message) -> Streams:
    """Streams in the state of a vector's preconditions."""
    profile, state = given["negotiated"], given.get("state", {})
    silence = "silence" in profile["caps"]
    streams = Streams(profile["up"], profile["down"], profile["max_payload"], silence=silence)
    opened, live = state.get("opened", {"up": 0, "down": 0}), state.get("stream")
    streams._up_id, streams._down_id = opened["up"] or -1, opened["down"]
    if live:
        up = live["id"] % 2 == 1
        if up:
            streams._up_id -= 2
        else:
            streams._down_id -= 2
        track = streams.open_upload(live["id"]) if up else streams.open_playback(live["id"])
        assert track
        # The setter that the contract allows for isolated arithmetic probes.
        track.packets, track.samples = live["packets"], live["samples"]
    return streams


def outcome(call: Callable[[], object], raw: bytes = b"") -> Message:
    """The result of one input in the words of the vectors."""
    try:
        result = call()
    except MediaGap as gap:
        return {"result": "cancel_turn", "reason": gap.reason}
    except MediaError as error:
        return {"result": "close", "code": error.code, "close": error.close}
    if result is None:
        return {"result": "discard"}
    shown: Message = {"result": "accept"}
    if isinstance(result, Frame):
        h = result.header
        samples = result.end - h.sample
        shown["media"] = {
            "stream": h.stream,
            "seq": h.seq,
            "sample": h.sample,
            "final": h.final,
            "payload_bytes": len(raw) - 16,
            "duration_ms": samples // (16 if h.stream % 2 else 24),
            "samples": samples,
            "end": result.end,
        }
    elif isinstance(result, End):
        shown |= {"packets": result.packets, "valid_samples": result.samples}
        shown["trimmed_samples"] = result.trimmed
    return shown


class Mirror(Server):
    """Feed media() first, since the binary channel reaches Streams without a turn check."""

    def attach(self, subject: Streams) -> None:
        self.subject = subject
        self.playbacks: list[Playback] = []
        self.heard = 0  # Samples that Streams released minus those the model heard.

    def media(self, raw: bytes) -> Message:
        def call() -> Frame | None:
            frame = self.subject.receive(raw)
            self._released(frame.audio if frame else None)
            return frame

        return outcome(call, raw)

    def _released(self, audio: Audio | None) -> None:
        self.heard += len(audio.pcm) // 2 if audio else 0

    def step(self, event: Event, now_ms: int = 0) -> Step:
        before, active = self.turn, self.active
        step = super().step(event, now_ms)
        if self.turn is not before:
            self.playbacks = []
        if isinstance(event, Receive):
            self._deliver(event.message, step, before.id if active else 0)
        elif event.action == "endpoint" and active and event.args["turn"] == before.id:
            self._decide_close(event.args, step)
        for effect in step.effects:
            if effect["effect"] == "send":
                self._committed(effect["message"])
            elif effect["effect"] == "hear":
                self.heard -= effect["samples"]
        assert self.heard == 0, "a sample was lost or released twice"
        if not self.active:
            self.subject.fence()
        if self.state == "closed":
            self.subject.close()
        self._compare()
        return step

    def _deliver(self, m: Message, step: Step, active: int) -> None:
        s, kind = self.subject, m["type"]
        if kind == "listen_open":
            if step.verdict == "discard":
                s.skip_upload(m["stream"])
            elif step.verdict == "accept" or step.rule == "IDS-2":
                self._agree(outcome(lambda: self._forward(m)), step)
        elif kind == "cancelled" and self.playbacks and step.rule in {"", "FEN-3"}:
            latest = self.playbacks[-1]
            if step.verdict != "discard" and m.get("playback_stream") == latest.stream:
                assert latest.may_stop_at(m["played"]) == (step.verdict == "accept")
        elif kind in FORWARDED and m["turn"] == active:
            self._agree(outcome(lambda: self._forward(m)), step)

    def _forward(self, m: Message) -> object:
        s = self.subject
        match m["type"]:
            case "listen_open":
                return s.open_upload(m["stream"], m["pre_samples"], manual=m["mode"] == "manual")
            case "silence":
                span = s.silence(m["stream"], m["sample"], m["samples"])
                self._released(span)
                return span
            case "listen_close":
                end = s.listen_close(m["stream"], m["reason"], m["packets"], m["samples"])
                self._released(end.audio if end else None)
                return end
        names = ("stream", "accepted", "played", "queued_ms", "underruns", "drained")
        report: list[Any] = [m[name] for name in names]
        return s.playout(*report)

    def _agree(self, got: Message, step: Step) -> None:
        verdict = "fatal" if got["result"] == "close" else got["result"]
        code = got.get("code", got.get("reason", ""))
        assert (verdict, code) == (step.verdict, step.code), step.rule
        for effect in step.effects:
            if effect["effect"] == "boundary":
                counts = (got["packets"], got["valid_samples"], got["trimmed_samples"])
                assert counts == (effect["packets"], effect["samples"], effect["trimmed"])

    def _decide_close(self, args: Message, step: Step) -> None:
        end = self.subject.stop_upload(args["stream"], args["reason"])
        assert (end is None) == (step.verdict == "refuse"), step.rule
        if end:
            self._agree(outcome(lambda: end), step)

    def _committed(self, m: Message) -> None:
        s = self.subject
        match m["type"]:
            case "media_begin":
                assert m["stream"] == s.next_playback
                playback = s.open_playback(m["stream"])
                assert playback
                self.playbacks.append(playback)
            case "media":
                header = Header(m["stream"], m["seq"], m["sample"], m["final"])
                assert s.commit(header.encode(bytes.fromhex(m["payload"]), s.down))
            case "media_end":
                assert s.end_playback(m["stream"], m["packets"], m["samples"])

    def _compare(self) -> None:
        s, live = self.subject, self.streams["up"]
        assert max(s._up_id, 0) == self.opened["up"]
        upload = s._upload if s._upload and not s._upload.ended else None
        assert (upload is None) == (live is None)
        if upload and live:
            assert (upload.packets, upload.samples) == (live.packets, live.position)
        if s._playback:
            sent = self.turn.outputs[-1].sent
            assert (s._playback.packets, s._playback.samples) == (sent.packets, sent.position)
