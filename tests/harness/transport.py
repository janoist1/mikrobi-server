"""One v1 codec for asyncio queues and loopback WebSockets."""

import asyncio
import json
import struct
from dataclasses import dataclass

from tests.harness.contracts import Frame, Port
from tests.harness.trace import Trace
from tests.pr_005.model import Do, Endpoint, Event, Message, Receive
from tests.pr_005.view import View
from tests.pr_005.wire import check_control, decode_media, parse_text, well_formed


@dataclass
class MemoryPort:
    incoming: asyncio.Queue[Frame | None]
    outgoing: asyncio.Queue[Frame | None]
    closed: bool = False
    eof: bool = False

    async def send(self, frame: Frame) -> None:
        if self.closed:
            raise EOFError
        await self.outgoing.put(frame)

    async def receive(self) -> Frame:
        if self.eof:
            raise EOFError
        frame = await self.incoming.get()
        if frame is None:
            self.eof = True
            raise EOFError
        return frame

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            await self.outgoing.put(None)

    def check_drained(self) -> None:
        """After both peers return, only the EOF sentinel may be unread."""
        assert self.closed, "SES-3: unclosed endpoint"
        if not self.eof:
            trailing = self.incoming.get_nowait()
            assert trailing is None, "FEN-1: late write"
        assert self.incoming.empty(), "SES-3: traffic after close"


def duplex() -> tuple[MemoryPort, MemoryPort]:
    up: asyncio.Queue[Frame | None] = asyncio.Queue(8)
    down: asyncio.Queue[Frame | None] = asyncio.Queue(8)
    return MemoryPort(down, up), MemoryPort(up, down)


def encode(m: Message, sid: str) -> Frame:
    if m["type"] == "media":
        head = struct.pack(">BBHIII", 1, m["final"], 0, m["stream"], m["seq"], m["sample"])
        return head + bytes.fromhex(m["payload"])
    envelope = {} if m["type"] in ("hello", "hello_ack") else {"sid": sid}
    return json.dumps({"v": 1, **envelope, **m}, separators=(",", ":"))


def decode(raw: Frame, endpoint: Endpoint) -> Message:
    if isinstance(raw, bytes):
        return decode_media(raw, endpoint.incoming, 20, 512)
    sender = "D" if endpoint.incoming == "up" else "S"
    return check_control(parse_text(raw.encode()), sender, endpoint.sid, endpoint.caps)


class Peer:
    """Own one PR-005 endpoint. View tracks only committed and received messages."""

    def __init__(self, port: Port, model: Endpoint, trace: Trace):
        self.port, self.model, self.trace = port, model, trace
        self.role = "D" if model.outgoing == "up" else "S"
        self.view = View()
        self.model.inspect = lambda m: well_formed(bytes.fromhex(m["payload"]), 20)

    async def act(self, action: str, **args: object) -> None:
        await self._step(Do(action, args))

    async def read(self) -> Message:
        m = decode(await self.port.receive(), self.model)
        await self._step(Receive(m))
        return m

    async def expect(self, kind: str) -> Message:
        message = await self.read()
        if message["type"] != kind:
            raise AssertionError(f"expected {kind}")
        return message

    async def _step(self, event: Event) -> None:
        abort = self.role == "D" and (
            (isinstance(event, Do) and event.action == "cancel")
            or (isinstance(event, Receive) and event.message["type"] == "cancel")
        )
        if abort:
            self.trace.mark("device_abort_received")
        result = self.model.step(event, self.trace.clock.now // 1000)
        if abort:
            assert not self.model.active
            self.trace.mark("device_abort_turn_fenced")
            assert not self.model.queue
            self.trace.mark("device_abort_output_dropped")
            assert not any(self.model.streams.values())
            self.trace.mark("device_abort_local_work_stopped")
        assert result.verdict == "accept", result.rule
        if isinstance(event, Receive):
            sender = "S" if self.role == "D" else "D"
            message = event.message
            self._observe(sender, message)
        for effect in result.effects:
            match effect["effect"]:
                case "send":
                    message = effect["message"]
                    self._observe(self.role, message)
                    await self.port.send(encode(message, self.model.sid))
                case "play":
                    self.trace.played += effect["samples"]
                case "show":
                    self.trace.shown += 1

    def _observe(self, sender: str, message: Message) -> None:
        if message["type"] == "hello_ack":
            self.view = View(self.model.sid, self.model.frame)
        elif message["type"] not in {"hello", "goodbye"}:
            self.view.check_emission(sender, message)
            self.view.apply(sender, message)
