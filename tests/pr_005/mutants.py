"""Deliberate lifecycle bugs. Each switches off the model's own `check()`, so only the harness,
which a real implementation will also face, can catch it."""

from dataclasses import dataclass
from typing import NoReturn

from tests.pr_005.model import Endpoint, Message, Stream, Turn
from tests.pr_005.roles import Device, Server


class Unchecked(Endpoint):
    def check(self) -> None:
        pass


class LateAudio(Unchecked, Server):
    """The synthesis callback skips the fence and writes to the cancelled stream."""

    def do_pcm(self, sid: str, turn: int, valid: int, payload: str) -> None:
        if not self.active and self.opened["down"]:
            self._send("media", stream=self.opened["down"], payload=payload, seq=0, sample=0)
            self.effects[-1]["message"]["final"] = False
            return
        super().do_pcm(sid, turn, valid, payload)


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


class ReusedStream(Unchecked, Server):
    """A new playback reuses the ID of the stream that was fenced or drained before it."""

    def _next_stream(self, way: str) -> int:
        return max(2, self.opened[way]) if way == "down" else super()._next_stream(way)


class ForgottenOpen(Unchecked, Device):
    """An open that crossed the fence is dropped without retiring its stream ID."""

    def _retire_open(self, way: str, stream: int) -> NoReturn:
        before = self.opened[way]
        try:
            super()._retire_open(way, stream)
        finally:
            self.opened[way] = before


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

    def do_endpoint(self, sid: str, turn: int, reason: str) -> None:
        stream = self.streams["up"]
        if stream and stream.held:
            stream.held, stream.position = False, stream.position + stream.frame
        super().do_endpoint(sid, turn, reason)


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


class ReplayedTurn(Unchecked, Server):
    """An unfinished turn is stored as settled and comes back as context."""

    def _end_session(self) -> None:
        self.active = False
        super()._end_session()

    def _resume(
        self, offer: Message | None, selected: bool
    ) -> tuple[str, tuple[tuple[str, int], ...]]:
        record = self.records.get(offer["sid"]) if offer else None
        if offer and record and record.settled == offer["turn"] + 1:
            offer = {**offer, "turn": record.settled}
        return super()._resume(offer, selected)


class ForeignResume(Unchecked, Server):
    """Resume trusts the session ID without comparing the authenticated principal."""

    def _resume(
        self, offer: Message | None, selected: bool
    ) -> tuple[str, tuple[tuple[str, int], ...]]:
        if offer and (record := self.records.get(offer["sid"])):
            self.principal = record.principal
        return super()._resume(offer, selected)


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
    Mutant("playback_after_fence", "FEN-1", device=LatePlayback),
    Mutant("fence_without_mute", "FEN-1", device=MissingMute),
    Mutant("second_cancelled", "FEN-3", server=SecondAck),
    Mutant("crossed_cancel_unanswered", "FEN-4|FEN-5", server=SilentCrossing),
    Mutant("fenced_open_forgotten", "ERR-2", device=ForgottenOpen),
    Mutant("reused_stream_id", "IDS-2", server=ReusedStream),
    Mutant("reopen_before_settlement", "TRN-2", device=EagerReopen),
    Mutant("capture_during_playback", "HDX-1", device=DuplexCapture),
    Mutant("padding_in_accepted_count", "CLO-2", server=PaddingHeard),
    Mutant("resume_replays_turn", "RES-3", server=ReplayedTurn),
    Mutant("resume_ignores_principal", "RES-2", server=ForeignResume),
]
