"""Deliberate bugs in the handling of a blocked writer, next to those in `mutants`."""

import copy
from typing import Any

from tests.pr_005.model import (
    SURVIVES_FENCE,
    UPLOAD,
    Do,
    Endpoint,
    Event,
    Message,
    Step,
    Stream,
)
from tests.pr_005.mutants import Mutant, Unchecked, lying
from tests.pr_005.roles import Device, Server
from tests.pr_005.scripts import WRITES


def keeping_writer(base: type[Endpoint]) -> Any:
    """The end of the session leaves the socket state and the queued controls behind."""

    class KeepingWriter(Unchecked, base):  # type: ignore[misc, valid-type]
        def _end_session(self) -> None:
            queue, blocked = self.queue, self.blocked
            super()._end_session()
            self.queue, self.blocked = [m for m in queue if m["type"] in SURVIVES_FENCE], blocked

    return KeepingWriter


def counting_queue(base: type[Endpoint]) -> Any:
    """The peer may refer to packets that still wait in the queue."""

    class CountingQueue(Unchecked, base):  # type: ignore[misc, valid-type]
        def _receive(self, m: Message) -> None:
            turn = self.turn
            stream = turn.capture if self.outgoing == "up" else next(reversed(turn.outputs), None)
            if stream is None:
                super()._receive(m)
                return
            sent, stream.sent = stream.sent, copy.deepcopy(stream.sent)
            for waiting in self.queue:
                stream.sent.extend(waiting, stream.frame)
            try:
                super()._receive(m)
            finally:
                stream.sent = sent

    return CountingQueue


def ignoring_queue(base: type[Endpoint]) -> Any:
    """A control counts as known to the peer although it still waits."""

    class IgnoringQueue(Unchecked, base):  # type: ignore[misc, valid-type]
        def _waits(self, *kinds: str) -> bool:
            return False

    return IgnoringQueue


class StaleUpload(Unchecked, Device):
    """The packets and the close that waited are written after S has closed the upload."""

    def _withdraw(self, kinds: set[str]) -> None:
        if kinds != UPLOAD:
            super()._withdraw(kinds)


class FencedOutput(Unchecked, Server):
    """A cancel stops new output, but what already waits is still written."""

    def _withdraw(self, kinds: set[str]) -> None:
        pass


class LastReportOnly(Unchecked, Device):
    """`cancelled` repeats the last periodic report instead of asking the speaker."""

    told = (0, 0)  # Stream and played samples of the last report.

    def _send(self, kind: str, /, **fields: Any) -> None:
        if kind == "playout":
            self.told = fields["stream"], fields["played"]
        if kind == "cancelled" and "played" in fields:
            stream, played = self.told
            fields["played"] = played if stream == fields["playback_stream"] else 0
        super()._send(kind, **fields)


class DrainedInQueue(Unchecked, Device):
    """A drain that was never reported lets a late open pass as a crossing."""

    def _send(self, kind: str, /, **fields: Any) -> None:
        super()._send(kind, **fields)
        if fields.get("drained"):
            self.turn.shown = "reply"


class WorkBlind(Unchecked, Device):
    """A capture callback is accepted by its IDs, which a withdrawn open gives back."""

    def _capture(self, work: int) -> Stream:
        return super()._capture(self.turn.work)


class UnwrittenEnd(Unchecked, Server):
    """The resume record counts a turn although D was never told that it is over."""

    def _end_session(self) -> None:
        self.closed = self.turn.id - self.active
        super()._end_session()


def ignoring(base: type[Endpoint], action: str) -> Any:
    """An endpoint that accepts one kind of local action and then silently does nothing."""

    class Ignoring(Unchecked, base):  # type: ignore[misc, valid-type]
        def step(self, event: Event, now_ms: int = 0) -> Step:
            if event != Do(action, getattr(event, "args", {})):
                return super().step(event, now_ms)
            tried = super(Ignoring, copy.deepcopy(self)).step(event, now_ms)
            return tried if tried.verdict == "refuse" else Step("accept")

    return Ignoring


WRITER = [
    Mutant("device_writer_outlives_session", "SES-3: D", device=keeping_writer(Device)),
    Mutant("server_writer_outlives_session", "SES-3: S", server=keeping_writer(Server)),
    Mutant("upload_written_after_close", "FEN-1: D wrote", device=StaleUpload),
    Mutant("fenced_output_written", "FEN-1: S wrote", server=FencedOutput),
    Mutant("acknowledges_last_report", "FEN-3: played", device=LastReportOnly),
    Mutant("queued_drain_counts", "ERR-1: D took .*media_begin", device=DrainedInQueue),
    Mutant("queued_packets_playable", "ERR-1: S took .*playout", server=counting_queue(Server)),
    Mutant("queued_packets_closed", "ERR-1: D took .*listen_close", device=counting_queue(Device)),
    Mutant("queued_turn_end_seen", "ERR-1: S took .*wake_event", server=ignoring_queue(Server)),
    Mutant("queued_open_seen", "ERR-1: D took .*transcript", device=ignoring_queue(Device)),
    Mutant("callback_ignores_generation", "FEN-6: D performed", device=WorkBlind),
    Mutant("unwritten_end_counts", "RES-2: future", server=UnwrittenEnd),
    *(
        Mutant(f"ignored_{action}", f"SILENT: D .*{action}", device=ignoring(Device, action))
        for action in ("wake", "notify", "listen", "frame", "silence", "stop", "cancel")
    ),
    *(
        Mutant(f"ignored_server_{action}", f"SILENT: S .*{action}", server=ignoring(Server, action))
        for action in WRITES
        if hasattr(Server, f"do_{action}")
    ),
    Mutant(
        "drain_not_told",
        "MED-9: drained is False",
        device=lying(Device, "playout", lambda _m: {"drained": False}),
    ),
    Mutant("ignored_render", "MED-9: nothing|SILENT", device=ignoring(Device, "render")),
    Mutant("ignored_tail_clear", "HDX-1: D refused", device=ignoring(Device, "tail_clear")),
]
