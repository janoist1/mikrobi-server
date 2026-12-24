"""Deliberate lifecycle bugs. Each switches off the model's own `check()`, so only the harness,
which a real implementation will also face, can catch it."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, NoReturn

from tests.pr_005.model import Do, Endpoint, Event, Message, Step, Stream, Turn
from tests.pr_005.roles import Device, Record, Scope, Server


class Unchecked(Endpoint):
    def check(self) -> None:
        pass


Change = Callable[[Message], Message]


def lying(base: type[Endpoint], effect: str, change: Change) -> Any:
    """An endpoint that works correctly but tells one thing wrongly, in a message or an effect."""

    class Lying(Unchecked, base):  # type: ignore[misc, valid-type]
        def step(self, event: Event, now_ms: int = 0) -> Step:
            step = super().step(event, now_ms)
            decided = () if event == Do("unblock") else step.effects
            for shown in decided:
                told = shown.get("message", shown)
                if told.get("type", told.get("effect")) == effect:
                    told |= change(told)
            return step

    return Lying


def silent(base: type[Endpoint], hidden: str) -> Any:
    """An endpoint that never shows one kind of effect."""

    class Silent(Unchecked, base):  # type: ignore[misc, valid-type]
        def _effect(self, effect: str, **values: Any) -> None:
            if effect != hidden:
                super()._effect(effect, **values)

    return Silent


class LateAudio(Unchecked, Server):
    """The synthesis callback skips the fence and writes to the cancelled stream."""

    def do_pcm(self, sid: str, turn: int, stream: int, valid: int, payload: str) -> None:
        if not self.active and self.opened["down"]:
            self._send(
                "media", stream=self.opened["down"], payload=payload, seq=0, sample=0, final=False
            )
            return
        super().do_pcm(sid, turn, stream, valid, payload)


class LateTool(Unchecked, Server):
    """A tool request that was validated before the cancel is still dispatched."""

    def do_tool(self, sid: str, turn: int, call: str) -> None:
        if not self.active and self.turn.id:
            self._send_turn("call", id=call, name="status", args={}, ttl_ms=1000)
            return
        super().do_tool(sid, turn, call)


class EpochBlindCallback(Unchecked, Server):
    """Callbacks compare the turn but not the session, and turn IDs restart after a reconnect."""

    def _callback(self, sid: str, turn: int) -> None:
        super()._callback(self.sid, turn)


class StreamBlindCallback(Unchecked, Server):
    """A callback of the filler writes into the answer that replaced it in the same turn."""

    def _stream_callback(self, way: str, sid: str, turn: int, stream: int) -> Stream:
        live = self.streams[way]
        return super()._stream_callback(way, sid, turn, live.id if live else stream)


class ReusedStream(Unchecked, Server):
    """A new playback reuses the ID of the stream that was fenced or drained before it."""

    def _next_stream(self, way: str) -> int:
        return max(2, self.opened[way]) if way == "down" else super()._next_stream(way)


class ForgottenOpen(Unchecked, Device):
    """An open that crossed the fence is dropped without retiring its stream ID."""

    def _retire_open(self, way: str, turn: int, stream: int) -> NoReturn:
        before = self.opened[way]
        try:
            super()._retire_open(way, turn, stream)
        finally:
            self.opened[way] = before


class DiscardWithEffect(Unchecked, Device):
    """A call for a fenced turn is counted as discarded, but only after it was executed."""

    def _receive(self, m: Message) -> None:
        if m["type"] == "call":
            self._effect("execute", id=m["id"])
        super()._receive(m)


class SecondAck(Unchecked, Server):
    """The end of a crossed cancel is acknowledged again."""

    def on_cancelled(self, m: Message) -> None:
        super().on_cancelled(m)
        self._acknowledge()


class SilentCrossing(Unchecked, Server):
    """A peer that already cancelled, or ended the turn, does not acknowledge the other cancel."""

    def on_cancel(self, m: Message) -> None:
        if self.active:
            super().on_cancel(m)


class EagerReopen(Unchecked, Device):
    """The next turn opens while the cancel of the previous one is unacknowledged."""

    def _may_open(self) -> bool:
        return self.state == "open" and not self.active


class OvertakenAck(Unchecked, Device):
    """The acknowledgement waits in a queue and the next open is written before it."""

    queued: Message | None = None

    def _acknowledge(self) -> None:
        super()._acknowledge()
        self.queued = self.effects.pop()

    def do_wake(self, greeting: bool) -> None:
        super().do_wake(greeting)
        self.effects += [self.queued] if self.queued else []
        self.queued = None


class WrongPlayed(Unchecked, Device):
    """The acknowledgement names the stream but never says how much of it was heard."""

    def _acknowledge(self) -> None:
        super()._acknowledge()
        message = self.effects[-1]["message"]
        if "played" in message:
            message["played"] = 0


class KeptBoundary(Unchecked, Device):
    """After a crossed close the device keeps the counts that it submitted itself."""

    def _close_upload(self, packets: int, samples: int) -> None:
        if self.turn.phase == "capture":
            super()._close_upload(packets, samples)


class SilentSuccess(Unchecked, Server):
    """A turn whose synthesis gave no audio is reported as `ok`."""

    def do_complete(self, sid: str, turn: int, outcome: str, following: str = "idle") -> None:
        super().do_complete(sid, turn, outcome, following)
        if outcome == "failed":
            self.effects[-1]["message"]["outcome"] = "ok"


class EmptySynthesis(Unchecked, Server):
    """`empty`, which means empty recognition, is used for empty synthesis."""

    def do_complete(self, sid: str, turn: int, outcome: str, following: str = "idle") -> None:
        super().do_complete(sid, turn, outcome, following)
        if outcome == "failed" and self.turn.outputs:
            self.effects[-1]["message"]["outcome"] = "empty"


class AnswerAfterAnswer(Unchecked, Server):
    """Every sentence of an answer gets a stream of its own."""

    def do_reply(self, sid: str, turn: int, kind: str) -> None:
        super().do_reply(sid, turn, kind)
        self.sentence = 0

    def do_complete(self, sid: str, turn: int, outcome: str, following: str = "idle") -> None:
        main = self.turn.main if self.active else None
        if main and outcome == "ok" and not self.sentence:
            self.sentence = 1
            self._open_stream("down", self._next_stream("down"))
            fields = {"stream": self.opened["down"], "role": self.turn.kind}
            self._send_turn("media_begin", **fields)
            return
        super().do_complete(sid, turn, outcome, following)

    sentence = 0


class FillerIsAnswer(Unchecked, Server):
    """A heard filler makes the turn `ok`, although the answer stream was empty."""

    def do_complete(self, sid: str, turn: int, outcome: str, following: str = "idle") -> None:
        heard = any(stream.played for stream in self.turn.outputs)
        super().do_complete(sid, turn, outcome, following)
        if outcome == "failed" and heard:
            self.effects[-1]["message"]["outcome"] = "ok"


class SecondUpload(Unchecked, Device):
    """The microphone opens again in a turn that already had its upload."""

    def do_listen(self, mode: str, pre: int, work: int, origin: str = "button") -> None:
        if self.active and self.turn.phase == "thinking":
            self.turn.phase = "reserved"
        super().do_listen(mode, pre, work, origin)


class SecondTranscript(Unchecked, Server):
    """A late recognition result is shown although the final one was already sent."""

    def do_text(self, sid: str, turn: int, final: bool) -> None:
        if self._is_active(turn) and sid == self.sid:
            self.turn.final_text = False
        super().do_text(sid, turn, final)


class CueAfterEnd(Unchecked, Server):
    """An expression arrives after the end of its stream was announced."""

    def do_cue(self, sid: str, turn: int, stream: int) -> None:
        live = self._stream_callback("down", sid, turn, stream)
        self._send_turn("cue", stream=stream, sample=live.position, emotion="happy")


class DuplexCapture(Unchecked, Device):
    """Capture opens during playback or while the speaker tail is still audible."""

    def do_listen(self, mode: str, pre: int, work: int, origin: str = "button") -> None:
        speaker, self.speaker = self.speaker, "idle"
        try:
            super().do_listen(mode, pre, work, origin)
        finally:
            self.speaker = speaker


class MissingMute(Unchecked, Device):
    """The fence drops the stream but leaves the output running."""

    def _fence(self) -> None:
        speaker, self.speaker = self.speaker, "idle"
        super()._fence()
        self.speaker = speaker


class PaddingHeard(Unchecked, Server):
    """An authoritative close counts the padded frame whose length was never committed."""

    def do_endpoint(self, sid: str, turn: int, stream: int, reason: str) -> None:
        live = self.streams["up"]
        super().do_endpoint(sid, turn, stream, reason)
        if live and live.held:
            message = self.effects[-1]["message"]
            message |= {"packets": live.packets, "samples": live.position + live.frame}


class LatePlayback(Unchecked, Device):
    """The output callback keeps draining PCM that was queued before the fence."""

    stale: tuple[Turn, Stream] | None = None

    def _fence(self) -> None:
        if self.active and (stream := self.streams["down"]):
            self.stale = self.turn, stream
        super()._fence()

    def do_render(self, sid: str, turn: int, stream: int, report: bool = True) -> None:
        if not self.active and self.stale and self.stale[1].position:
            self._effect("play", stream=stream, samples=1)
            return
        super().do_render(sid, turn, stream, report)


Restored = tuple[str, tuple[tuple[str, int], ...]]


class UnfinishedTurn(Unchecked, Server):
    """The turn that was active when the connection was lost is stored as retired."""

    def _end_session(self) -> None:
        self.closed = self.turn.id
        super()._end_session()


class AnyScope(Unchecked, Server):
    """Resume trusts the session ID without comparing what admission resolved."""

    def _resume(self, offer: Message | None, selected: bool) -> Restored:
        if offer and (record := self.records.get(offer["sid"])):
            self.scope = record.scope
        return super()._resume(offer, selected)


class PrincipalOnly(Unchecked, Server):
    """Resume compares the principal but not the device and household it resolves to."""

    def do_admit(self, scope: Scope) -> None:
        super().do_admit(scope)
        self.records |= self.hidden

    def _forget(self, sids: Iterable[str]) -> None:
        self.hidden = {sid: self.records[sid] for sid in sids if sid in self.records}
        super()._forget(self.hidden)

    def _resume(self, offer: Message | None, selected: bool) -> Restored:
        if offer and (record := self.records.get(offer["sid"])):
            same = record.scope.principal == self.scope.principal
            self.scope = record.scope if same else self.scope
        return super()._resume(offer, selected)

    hidden: dict[str, Record] = {}


class SurvivingRecord(Unchecked, Server):
    """A record outlives a rebinding or a revocation and works again afterwards."""

    def _forget(self, sids: Iterable[str]) -> None:
        if self.state == "open" and self.unconfirmed:
            super()._forget(sids)


class SpentByAck(Unchecked, Server):
    """The record is deleted with `hello_ack`, so a lost acknowledgement loses the context."""

    def on_hello(self, m: Message) -> None:
        super().on_hello(m)
        self._forget(self.unconfirmed)


class ConfirmedByAnySocket(Unchecked, Server):
    """What confirms an acknowledgement is not tied to the socket that carried it."""

    def do_admit(self, scope: Scope) -> None:
        pending = self.unconfirmed
        super().do_admit(scope)
        self.unconfirmed = pending

    def _receive(self, m: Message) -> None:
        if m["type"] != "hello":
            self._forget(self.unconfirmed)
        super()._receive(m)


class EarlyMessages(Unchecked, Server):
    """Messages are handled before the hello."""

    def _may_start(self, m: Message) -> bool:
        return True


class OpenAfterRevocation(Unchecked, Server):
    """A revocation deletes the records but leaves the live socket open."""

    def do_revoke(self, principal: str) -> None:
        self._forget(list(self.records))


class LastWords(Unchecked, Server):
    """The end of the session still produces a message for the unfinished turn."""

    def do_disconnect(self) -> None:
        super().do_disconnect()
        self._send_turn("turn_end", outcome="failed", next="idle")


class ReplayedReply(Unchecked, Server):
    """An accepted resume repeats the last reply."""

    def on_hello(self, m: Message) -> None:
        super().on_hello(m)
        if self.context:
            self._send("reply_begin", turn=1, kind="answer")


class NeverSpent(Unchecked, Server):
    """The first client message does not consume the record, so an old offer works again."""

    def on_hello(self, m: Message) -> None:
        super().on_hello(m)
        self.unconfirmed = ()


@dataclass(frozen=True)
class Mutant:
    name: str
    rule: str
    device: type[Device] = Device
    server: type[Server] = Server


ALL = [
    Mutant("fence_skipped_for_audio", "FEN-1", server=LateAudio),
    Mutant("tool_after_cancel", "FEN-1", server=LateTool),
    Mutant("callback_ignores_session", "FEN-6", server=EpochBlindCallback),
    Mutant("callback_ignores_stream", "FEN-6", server=StreamBlindCallback),
    Mutant("playback_after_fence", "FEN-1", device=LatePlayback),
    Mutant("fence_without_mute", "FEN-1", device=MissingMute),
    Mutant("discard_has_effect", "FEN-5: D acted", device=DiscardWithEffect),
    Mutant("wrong_played_report", "FEN-3: played", device=WrongPlayed),
    Mutant("second_cancelled", "FEN-3", server=SecondAck),
    Mutant("crossed_cancel_unanswered", "FEN-3", server=SilentCrossing),
    Mutant("fenced_open_forgotten", "ERR-2", device=ForgottenOpen),
    Mutant("reused_stream_id", "IDS-2", server=ReusedStream),
    Mutant("reopen_before_settlement", "TRN-2", device=EagerReopen),
    Mutant("open_overtakes_acknowledgement", "TRN-2", device=OvertakenAck),
    Mutant("ok_without_audio", "TRN-5: .'ok'", server=SilentSuccess),
    Mutant("empty_after_synthesis", "TRN-5: .'empty'", server=EmptySynthesis),
    Mutant("ok_after_filler_only", "TRN-5: .'ok'", server=FillerIsAnswer),
    Mutant("second_reply_stream", "TRN-4: \\w+ after", server=AnswerAfterAnswer),
    Mutant("second_upload", "TRN-3: a second upload", device=SecondUpload),
    Mutant("second_transcript", "TRN-3: transcript", server=SecondTranscript),
    Mutant("cue_after_end", "TRN-4: cue", server=CueAfterEnd),
    Mutant("submitted_boundary_kept", "CLO-3: device", device=KeptBoundary),
    Mutant("capture_during_playback", "HDX-1", device=DuplexCapture),
    Mutant("padding_in_accepted_count", "CLO-2", server=PaddingHeard),
    Mutant("resume_stores_unfinished_turn", "RES-2: future", server=UnfinishedTurn),
    Mutant("resume_ignores_scope", "RES-2: foreign", server=AnyScope),
    Mutant("resume_ignores_binding", "RES-2: scope", server=PrincipalOnly),
    Mutant("record_survives_revocation", "RES-2: re", server=SurvivingRecord),
    Mutant(
        "record_spent_by_hello_ack", "RES-3: valid record refused after lost_ack", server=SpentByAck
    ),
    Mutant(
        "record_spent_by_other_socket",
        "RES-3: valid record refused after lost_ack",
        server=ConfirmedByAnySocket,
    ),
    Mutant("record_never_spent", "RES-3: used twice", server=NeverSpent),
    Mutant("message_before_hello", "NEG-1", server=EarlyMessages),
    Mutant("revoked_socket_stays_open", "ADM-6: revocation", server=OpenAfterRevocation),
    Mutant("message_after_session_end", "SES-3", server=LastWords),
    Mutant("reply_replayed_after_resume", "RES-4", server=ReplayedReply),
    # One untrue statement each
    Mutant(
        "session_id_reused",
        "RES-1",
        server=lying(Server, "hello_ack", lambda m: {"sid": "s1"}),
    ),
    Mutant("speaker_stays_silent", "MED-9: (played|nothing)", device=silent(Device, "play")),
    Mutant(
        "speaker_plays_padding",
        "MED-9: the speaker",
        device=lying(Device, "play", lambda m: {"samples": m["samples"] + 999}),
    ),
    Mutant(
        "speaker_skips_samples",
        "MED-9: played differs",
        device=lying(Device, "play", lambda m: {"samples": m["samples"] - 1}),
    ),
    Mutant(
        "playout_ahead_of_accepted",
        "MED-9: played$",
        device=lying(Device, "playout", lambda m: {"accepted": 0, "drained": False}),
    ),
    Mutant(
        "playout_counts_too_many",
        "MED-9: accepted$",
        device=lying(Device, "playout", lambda m: {"accepted": m["accepted"] + 1}),
    ),
    Mutant(
        "queue_counts_played_audio",
        "MED-9: queued",
        device=lying(Device, "playout", lambda m: {"queued_ms": m["accepted"] * 60 + 1}),
    ),
    Mutant(
        "drained_before_end",
        "MED-9: drained",
        device=lying(Device, "playout", lambda m: {"drained": True}),
    ),
    Mutant(
        "underruns_reset",
        "MED-9: underruns",
        device=lying(Device, "playout", lambda m: {"underruns": int(not m["drained"])}),
    ),
    Mutant(
        "skipped_turn_id",
        "IDS-1",
        device=lying(Device, "wake_event", lambda m: {"turn": m["turn"] + 1}),
    ),
    Mutant(
        "media_sequence_repeated",
        "MED-4",
        server=lying(Server, "media", lambda m: {"seq": 0}),
    ),
    Mutant(
        "media_on_other_stream",
        "IDS-3",
        server=lying(Server, "media", lambda m: {"stream": m["stream"] + 2}),
    ),
    Mutant(
        "wrong_end_count",
        "MED-8: end counts",
        server=lying(Server, "media_end", lambda m: {"packets": m["packets"] + 1}),
    ),
    Mutant(
        "untrimmed_end",
        "MED-8: playback end",
        device=lying(
            Device, "boundary", lambda m: {"samples": m["samples"] + m["trimmed"], "trimmed": 0}
        ),
    ),
    Mutant(
        "recognition_hears_padding",
        "CLO-3: recognized",
        server=lying(Server, "hear", lambda m: {"samples": m["samples"] + 1}),
    ),
    Mutant(
        "silence_off_the_clock",
        "MED-7: clock",
        device=lying(Device, "silence", lambda m: {"sample": m["sample"] + m["samples"]}),
    ),
    Mutant(
        "answer_kind_for_greeting",
        "TRN-3: reply",
        server=lying(Server, "reply_begin", lambda m: {"kind": "answer"}),
    ),
    Mutant(
        "filler_in_greeting",
        "TRN-4: filler after",
        server=lying(
            Server, "media_begin", lambda m: {"role": m["role"].replace("greeting", "filler")}
        ),
    ),
    Mutant(
        "listen_after_notice",
        "TRN-5: .*notice turn",
        server=lying(Server, "turn_end", lambda m: {"next": "listen"}),
    ),
    Mutant(
        "sleep_after_empty_recognition",
        "TRN-5: .'empty', 'sleep'",
        server=lying(Server, "turn_end", lambda m: {"next": "sleep"}),
    ),
]
