"""Deliberate lifecycle bugs. Each switches off the model's own `check()`, so only the harness,
which a real implementation will also face, can catch it."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import NoReturn

from tests.pr_005.model import Endpoint, Message, Stream, Turn
from tests.pr_005.roles import Device, Record, Scope, Server


class Unchecked(Endpoint):
    def check(self) -> None:
        pass


class LateAudio(Unchecked, Server):
    """The synthesis callback skips the fence and writes to the cancelled stream."""

    def do_pcm(self, sid: str, turn: int, stream: int, valid: int, payload: str) -> None:
        if not self.active and self.opened["down"]:
            self._send("media", stream=self.opened["down"], payload=payload, seq=0, sample=0)
            self.effects[-1]["message"]["final"] = False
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

    def do_complete(self, sid: str, turn: int, outcome: str) -> None:
        super().do_complete(sid, turn, outcome)
        if outcome == "failed":
            self.effects[-1]["message"]["outcome"] = "ok"


class EmptySynthesis(Unchecked, Server):
    """`empty`, which means empty recognition, is used for empty synthesis."""

    def do_complete(self, sid: str, turn: int, outcome: str) -> None:
        super().do_complete(sid, turn, outcome)
        if outcome == "failed" and self.turn.outputs:
            self.effects[-1]["message"]["outcome"] = "empty"


class DuplexCapture(Unchecked, Device):
    """Capture opens during playback or while the speaker tail is still audible."""

    def do_listen(self, mode: str, pre: int) -> None:
        speaker, self.speaker = self.speaker, "idle"
        try:
            super().do_listen(mode, pre)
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

    def do_render(self, sid: str, turn: int, stream: int) -> None:
        if not self.active and self.stale and self.stale[1].position:
            self._effect("play", stream=stream, samples=1)
            return
        super().do_render(sid, turn, stream)


Restored = tuple[str, tuple[tuple[str, int], ...]]


class UnfinishedTurn(Unchecked, Server):
    """The turn that was active when the connection was lost is stored as retired."""

    def _end_session(self) -> None:
        self.active = False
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
    Mutant("wrong_played_report", "FEN-3: reported", device=WrongPlayed),
    Mutant("second_cancelled", "FEN-3", server=SecondAck),
    Mutant("crossed_cancel_unanswered", "FEN-3", server=SilentCrossing),
    Mutant("fenced_open_forgotten", "ERR-2", device=ForgottenOpen),
    Mutant("reused_stream_id", "IDS-2", server=ReusedStream),
    Mutant("reopen_before_settlement", "TRN-2", device=EagerReopen),
    Mutant("open_overtakes_acknowledgement", "TRN-2", device=OvertakenAck),
    Mutant("ok_without_audio", "TRN-5: ok", server=SilentSuccess),
    Mutant("empty_after_synthesis", "TRN-5: empty", server=EmptySynthesis),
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
    Mutant("record_never_spent", "RES-3: used twice", server=NeverSpent),
]
