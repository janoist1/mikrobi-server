"""A sim robot on a real TLS socket: the PR-005 device model behind its own RFC 6455 client.

The framing is written here a second time on purpose. It shares nothing with addon/v1.
"""

import asyncio
import json
import ssl
from base64 import b64encode
from collections.abc import Callable
from os import urandom
from socket import AF_INET, SO_RCVBUF, SOCK_STREAM, SOL_SOCKET, socket
from typing import Any

from mikrobi.media.codec.opus import Encoder, Format
from tests.harness.transport import decode, encode
from tests.pr_005.model import Do, Message, Receive
from tests.pr_005.roles import Device
from tests.pr_005.view import View
from tests.pr_005.wire import well_formed

TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10
CAPS = ["half_duplex", "cancel", "playout", "silence", "tools", "expressions", "resume"]
VOICE = (b"\x00\x20" * 20 + b"\x00\xe0" * 20) * 8  # 20 ms of a 400 Hz square wave.
QUIET = bytes(len(VOICE))


def frame(op: int, payload: bytes, *, final: bool = True, masked: bool = True) -> bytes:
    head = bytes([op | (0x80 if final else 0)])
    flag, size = (0x80 if masked else 0), len(payload)
    head += bytes([flag | size]) if size < 126 else bytes([flag | 126]) + size.to_bytes(2)
    if not masked:
        return head + payload
    mask = urandom(4)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


class Socket(asyncio.Protocol):
    """The client's end of the cable."""

    def __init__(self) -> None:
        self.raw = bytearray()
        self.status = 0
        self.head = ""
        self.seen = 0
        """Bytes that arrived behind the HTTP head."""
        self.sent = 0
        self.lost = asyncio.Event()
        self.answered = asyncio.Event()
        self.paused = False
        self.on_frame: Callable[[int, bytes], None] = lambda op, payload: None
        self.transport: Any = None

    def connection_made(self, transport: Any) -> None:
        self.transport = transport

    def connection_lost(self, error: Exception | None) -> None:
        self.lost.set()
        self.answered.set()

    def data_received(self, data: bytes) -> None:
        self.raw += data
        if not self.status:
            if b"\r\n\r\n" not in self.raw:
                return
            head, _, rest = bytes(self.raw).partition(b"\r\n\r\n")
            self.head, self.raw = head.decode(), bytearray(rest)
            self.status = int(self.head.split(" ")[1])
            self.answered.set()
            data = rest
        self.seen += len(data)
        while self.status == 101 and self._next():
            pass

    def _next(self) -> bool:
        raw = self.raw
        if len(raw) < 2:
            return False
        assert raw[0] & 0xF0 == 0x80 and not raw[1] & 0x80, "fragmented, extended or masked"
        size, start = raw[1], 2
        assert size != 127, "longer than 65,535 bytes"
        if size == 126:
            size, start = int.from_bytes(raw[2:4]), 4
        if len(raw) < start or len(raw) < start + size:
            return False
        op, payload = raw[0] & 15, bytes(raw[start : start + size])
        del raw[: start + size]
        self.on_frame(op, payload)
        return True

    def write(self, data: bytes) -> None:
        self.sent += len(data)
        self.transport.write(data)

    def pause(self) -> None:
        self.paused = True
        self.transport.pause_reading()


class Robot:
    """One device over several connections. It keeps its model, so it can offer a resume."""

    def __init__(self, authority: str, secret: str, tls: ssl.SSLContext) -> None:
        self.authority, self.secret, self.tls = authority, secret, tls
        self.device = Device((20,), (20,))
        self.device.offer |= {"board": "sim", "caps": CAPS}
        self.device.inspect = lambda m: well_formed(bytes.fromhex(m["payload"]), 20)
        self.view = View()
        self.socket = Socket()
        self.log: list[Message] = []
        """Everything that the server sent on this connection, decoded."""
        self.stale: list[str] = []
        self.closed: int | None = None
        self.pings = 0
        self.pongs: list[bytes] = []
        self.answers_pings = True
        self.plays = True
        self.state: dict[str, Any] = {"level": 40}
        """What it tells of itself. A call of `volume` changes the level."""
        self.window = 0
        """A fixed receive buffer in bytes, or 0 for what the system chooses."""
        self.on_message: Callable[[Message], None] = lambda m: None
        self.answer: Callable[[Message], dict[str, Any]] = self._told
        """The status and the data for one call."""
        self._work = 0
        self._encoder = Encoder(Format(16_000, 20))

    # Connection

    def request(self, **changes: str | None) -> bytes:
        """The upgrade. A change replaces a header, None drops it. `line` is the request line."""
        fields: dict[str, str | None] = {
            "line": "GET /mikrobi/v1/ HTTP/1.1",
            "Host": self.authority,
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec_WebSocket_Version": "13",
            "Sec_WebSocket_Protocol": "mikrobi.v1",
            "Sec_WebSocket_Key": b64encode(urandom(16)).decode(),
            "Authorization": f"Bearer {self.secret}",
        }
        fields |= changes
        line = fields.pop("line")
        head = [f"{k.replace('_', '-')}: {v}" for k, v in fields.items() if v is not None]
        return "\r\n".join([str(line), *head, "", ""]).encode()

    async def dial(self, **changes: str | None) -> int:
        """Open TLS and ask for the upgrade. The HTTP status, or 0 for a cut connection."""
        self.socket = Socket()
        self.socket.on_frame = self._frame
        self.log, self.stale, self.closed = [], [], None
        port = int(self.authority.rpartition(":")[2])
        loop = asyncio.get_running_loop()
        cable = socket(AF_INET, SOCK_STREAM)
        cable.setblocking(False)
        if self.window:
            # Before the connect. A smaller window on an open one makes Linux drop the
            # acknowledgements of the peer.
            cable.setsockopt(SOL_SOCKET, SO_RCVBUF, self.window)
        await loop.sock_connect(cable, ("127.0.0.1", port))
        await loop.create_connection(
            lambda: self.socket, sock=cable, ssl=self.tls, server_hostname="127.0.0.1"
        )
        self.socket.transport.write(self.request(**changes))
        await self.socket.answered.wait()
        return self.socket.status

    def hello(self, *, resume: bool = False, **changes: Any) -> None:
        self.device.offer |= changes
        self.view = View()
        self.act("connect", resume=resume)

    def cut(self) -> None:
        self.act("disconnect")
        self.socket.transport.abort()

    # Messages

    def _frame(self, op: int, payload: bytes) -> None:
        if op == PING:
            self.pings += 1
            if self.answers_pings:
                self.socket.write(frame(PONG, payload))
        elif op == PONG:
            self.pongs.append(payload)
        elif op == CLOSE:
            self.closed = int.from_bytes(payload[:2])
            if self.device.state != "closed":
                self.act("disconnect")
            self.socket.transport.close()
        else:
            self._take(decode(payload if op == BINARY else payload.decode(), self.device))

    def _take(self, m: Message) -> None:
        self.log.append(m)
        if m["type"] == "call":
            self.tell("result", id=m["id"], **self.answer(m))
        elif m["type"] not in ("hello_ack", "goodbye", "error") and not self.view.is_stale("S", m):
            self.view.check_emission("S", m)
            self.view.apply("S", m)
        if self.device.state == "closed":  # The model never said hello here.
            return
        step = self.device.step(Receive(m))
        if step.verdict == "discard":
            self.stale.append(m["type"])
        else:
            assert step.verdict == "accept" or m["type"] == "error", (step, m)
            if m["type"] == "hello_ack":
                self.view.sid, self.view.frame = m["sid"], dict(self.device.frame)
            self._emit(step.effects)
        self.on_message(m)

    def _told(self, call: Message) -> dict[str, Any]:
        self.state |= call["args"]
        return {"status": "ok", "data": self.state}

    def _emit(self, effects: tuple[Message, ...]) -> None:
        for effect in effects:
            if effect["effect"] == "send":
                m = effect["message"]
                if m["type"] not in ("hello", "goodbye"):
                    self.view.check_emission("D", m)
                    self.view.apply("D", m)
                self.write(encode(m, self.sid))

    def write(self, message: str | bytes) -> None:
        text = isinstance(message, str)
        payload = message.encode() if isinstance(message, str) else message
        self.socket.write(frame(TEXT if text else BINARY, payload))

    def tell(self, kind: str, **fields: object) -> None:
        """A control outside the model."""
        self.write(json.dumps({"type": kind, "v": 1, "sid": self.sid, **fields}))

    def act(self, action: str, **args: Any) -> None:
        step = self.device.step(Do(action, args))
        assert step.verdict == "accept", step
        self._emit(step.effects)

    @property
    def sid(self) -> str:
        return str(self.device.sid)

    @property
    def flow(self) -> list[str]:
        """The controls of the server in order."""
        return [m["type"] for m in self.log if m["type"] != "media"]

    def last(self, kind: str) -> Message:
        return next(m for m in reversed(self.log) if m["type"] == kind)

    def heard(self, stream: int) -> tuple[int, int, int]:
        """The first sample, the packets and the end of one reply stream, checked for gaps."""
        packets = [m for m in self.log if m["type"] == "media" and m["stream"] == stream]
        assert [m["seq"] for m in packets] == list(range(len(packets)))
        assert [m["sample"] - packets[0]["sample"] for m in packets] == [
            480 * i for i in range(len(packets))
        ]
        end = next(m for m in self.log if m["type"] == "media_end" and m["stream"] == stream)
        assert end["packets"] == len(packets)
        return packets[0]["sample"], len(packets), end["samples"]

    # Voice

    def _quiet_speaker(self) -> None:
        if self.device.speaker == "tail":
            self.act("tail_clear")

    def wake(self, *, greeting: bool = True) -> None:
        self._quiet_speaker()
        self.act("wake", greeting=greeting)

    def listen(self, mode: str = "auto") -> None:
        self._quiet_speaker()
        self._work += 1
        self.act("listen", mode=mode, pre=0, work=self._work)

    def speak(self, *, voiced: bool) -> bool:
        """One packet of 20 ms. False once the upload is closed."""
        if self.device.streams["up"] is None:
            return False
        payload = self._encoder.encode(VOICE if voiced else QUIET).hex()
        self.act("frame", valid=320, payload=payload, work=self._work)
        return True

    def stop(self) -> None:
        self.act("stop", reason="stop", work=self._work)

    def render(self, *, report: bool) -> None:
        """One frame of the loudspeaker's own clock."""
        stream = self.device.streams["down"]
        if self.plays and stream and (stream.position > stream.played or stream.ended):
            ids = {"turn": self.device.turn.id, "stream": stream.id}
            dry = stream.position - stream.played <= 480
            self.act("render", sid=self.sid, report=report or dry, **ids)
