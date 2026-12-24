"""An observer between the robot and the server that reads both ways and can disturb them.

    async with relaying(server, plan) as relay:
        run = await talk(sim, relay, ...)
        relay.calls[0].sent("S", "turn_end")

It ends the TLS of both sides. Every message is decoded with the PR-005 reader, which shares no
code with either implementation, and held against what its sender may send:

- SenderRules look at one direction only. Its order is exact, so they hold with crossings and
  disturbances: no output of a turn after the sender ended it, no reused ID, no foreign session,
  no gap, whole Opus frames of the agreed length. What the other side has retired is a crossing
  until the sender shows that it knows: by a message of a later turn, or by playing the answer.
- The PR-005 View looks at both directions in the order of this observer, until a Plan changes
  something, because from then on the two sides have seen different conversations.

A violation is kept in `faults` and raised when the relay ends.
"""

import asyncio
import ssl
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from fcntl import ioctl
from pathlib import Path
from socket import AF_INET, IPPROTO_TCP, SO_RCVBUF, SOL_SOCKET, TCP_MAXSEG, socket
from termios import FIONREAD
from time import monotonic
from typing import Any, NamedTuple

from tests.integration.interop.rig import Server
from tests.integration.v1.robot import BINARY, CLOSE, PING, TEXT, frame
from tests.pr_005.model import RATE, Message, Outcome
from tests.pr_005.view import OPENERS, OTHER, WAY, View
from tests.pr_005.wire import check_control, decode_media, parse_text, well_formed

NARROW = 4_096  # Receive buffer of the relay, so that a side it does not read is stuck soon.
# Many small frames cost Linux more memory than the window admits. In a smaller buffer it drops
# them, and then the later acknowledgements too, so that nothing of ours reaches the server.
WIDE = 65_536 if sys.platform == "linux" else NARROW
SEGMENT = 536  # Linux sizes the send buffer of the robot by it. From 64 KiB it makes megabytes.
CONNECTIONS = Path("/proc/net/tcp")
STUCK = 2_048  # Bytes. A way that was cut with less in it was never full.
FULL_S = 5
FILL = 20
LEAVE_S = 2


type Frames = list[tuple[int, bytes]]


class Arrival(NamedTuple):
    """When a media packet of the server reached the relay."""

    stream: int
    seq: int
    at_us: int


class SenderRules:
    """What one side may never send, whatever the other side did."""

    def __init__(self, sender: str) -> None:
        self.sender = sender
        self.opened = self.ended = 0  # Turns.
        self.acknowledged: set[int] = set()
        self.stream = self.turn = 0  # Of the latest stream.
        self.packets = self.position = 0
        self.final = self.live = False
        self.prefixes = {(0, 0)}
        """Every (packets, samples) at which the other side may have stopped to accept."""

    def check(self, m: Message, step: int) -> None:
        kind = m["type"]
        if kind == "media":
            assert self.live and m["stream"] == self.stream, "media without its stream"
            assert self.turn > self.ended, "stale media"
            assert (m["seq"], m["sample"]) == (self.packets, self.position), "gap"
            assert not self.final, "media after the padded frame"
            self.packets, self.final = self.packets + 1, m["final"]
            self.position += 0 if m["final"] else step
            if not m["final"]:
                self.prefixes.add((self.packets, self.position))
            return
        turn = m.get("turn")
        if turn is None:
            return
        if kind == "cancelled":
            assert turn not in self.acknowledged, "cancelled twice"
            self.acknowledged.add(turn)
            self.ended = max(self.ended, turn)
            return
        assert turn > self.ended, f"stale {kind}"
        self.ended = turn - 1  # Nobody goes on before the earlier turn is settled (TRN-2).
        if self.sender == "D" and kind in OPENERS and turn != self.opened:
            assert turn == self.opened + 1, "reused turn"
            self.opened = turn
        if kind in {"listen_open", "media_begin"}:
            first = 1 if self.sender == "D" else 2
            assert m["stream"] == (self.stream + 2 if self.stream else first), "reused stream"
            self.stream, self.turn = m["stream"], turn
            self.packets = self.position = 0
            self.final, self.live = False, True
            self.prefixes = {(0, 0)}
        elif kind == "playout":
            self.live = False  # A reply follows the close of the upload, so the robot has read it.
        elif kind.startswith("speech_"):  # CLO-2: withdrawn with the upload.
            assert self.live and (turn, m["stream"]) == (self.turn, self.stream), (
                f"{kind} without its stream"
            )
        elif kind == "silence":
            assert self.live, "silence without its stream"
            self.position += m["samples"]
            self.prefixes.add((self.packets, self.position))
        elif kind == "media_end" or (kind == "listen_close" and self.sender == "D"):
            assert self.live, "a second end"
            extra = m["samples"] - self.position
            assert 0 < extra < step if self.final else extra == 0, "wrong end"
            assert m["packets"] == self.packets, "wrong packet count"
            self.live = False
        elif kind in {"cancel", "turn_end"}:
            self.ended = turn


@dataclass
class Call:
    """One connection of a robot."""

    status: int = 0
    log: list[tuple[str, Message]] = field(default_factory=list)
    """What each side sent, before any change."""
    arrivals: list[Arrival] = field(default_factory=list)
    closes: dict[str, int] = field(default_factory=dict)
    ack: Message = field(default_factory=dict)
    changed: bool = False
    ends: dict[str, asyncio.StreamWriter] = field(default_factory=dict)
    """Where the messages of a sender go."""
    view: View = field(default_factory=View)
    rules: dict[str, SenderRules] = field(
        default_factory=lambda: {side: SenderRules(side) for side in "DS"}
    )

    @property
    def server_leaves(self) -> bool:
        """It has sent a fatal error and not yet the close that follows. The robot answers the error
        with a close and a reset, and they can arrive before that close."""
        return "S" not in self.closes and any(m["fatal"] for m in self.sent("S", "error"))

    def sent(self, sender: str, kind: str) -> list[Message]:
        return [m for who, m in self.log if who == sender and m["type"] == kind]

    def read(self, sender: str, op: int, payload: bytes) -> Message:
        """Decode and judge one message of `sender`."""
        way = WAY[sender]
        if op == BINARY:
            assert self.ack, "media before the acknowledgement"
            m = decode_media(payload, way, self.ack[way], self.ack["max_payload"])
            assert m["final"] in (True, False) and well_formed(
                bytes.fromhex(m["payload"]), self.ack[way]
            ), "not one mono frame of the agreed length"
        else:
            sid, caps = self.ack.get("sid", ""), tuple(self.ack.get("caps", ()))
            m = check_control(parse_text(payload), sender, sid, caps)
        self.log.append((sender, m))
        if m["type"] == "hello_ack":
            assert not self.ack, "a second acknowledgement"
            self.ack = m
            self.view.sid = m["sid"]
            self.view.frame = {side: m[side] * RATE[side] // 1000 for side in ("up", "down")}
            return m
        if m["type"] in {"hello", "goodbye", "error", "capabilities", "call", "result"}:
            return m  # Of the session and not of a turn.
        self.rules[sender].check(m, self.view.frame[way])
        if sender == "S" and op == BINARY:
            self.arrivals.append(Arrival(m["stream"], m["seq"], int(monotonic() * 1e6)))
        if sender == "S" and m["type"] == "listen_close" and not self.changed:
            self._cross(m)
        if not self.changed and not self.view.is_stale(sender, m):
            self.view.check_emission(sender, m)
            self.view.apply(sender, m)
        return m

    def _cross(self, m: Message) -> None:
        """CLO-2, CLO-3. We have seen packets that the server had not, when it closed the upload.
        The view goes back to what the server accepted, and the rest is late media."""
        assert (m["packets"], m["samples"]) in self.rules["D"].prefixes, "CLO-2: no such boundary"
        if not self.view.is_stale("S", m):
            self.view.packets, self.view.position = m["packets"], m["samples"]
            self.view.sealed = False

    async def say(self, to: str, op: int, payload: bytes) -> None:
        """Put a message of our own into the stream towards `to`."""
        self.changed = True
        writer = self.ends[OTHER[to]]
        writer.write(frame(op, payload, masked=to == "S"))
        await writer.drain()


class Plan:
    """No disturbance. A test overrides what it needs."""

    async def request(self, head: bytes) -> bytes:
        return head

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        """The frames that go on. The direction waits until this returns."""
        return [(op, payload)]


@dataclass
class Relay:
    server: Server
    plan: Plan
    authority: str = ""
    calls: list[Call] = field(default_factory=list)
    faults: list[str] = field(default_factory=list)
    _tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    _pumps: set[asyncio.Task[None]] = field(default_factory=set)

    async def serve(self, robot: asyncio.StreamReader, out: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        call = Call()
        self.calls.append(call)
        writers = [out]
        try:
            head = await robot.readuntil(b"\r\n\r\n")
            head = head.replace(self.authority.encode(), self.server.authority.encode())
            reader, up = await self._dial()
            writers.append(up)
            up.write(await self.plan.request(head))
            answer = await reader.readuntil(b"\r\n\r\n")
            call.status = int(answer.split(b" ")[1])
            out.write(answer)
            if call.status == 101:
                call.ends = {"D": up, "S": out}
                await self._join(call, robot, reader)
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError):
            pass  # Both sides may cut the line at any time.
        except Exception as error:  # Ours. It must not look like a quiet robot.
            self.faults.append(f"the relay failed: {error!r}")
        finally:
            for writer in writers:
                writer.close()
            self._tasks.discard(task)

    async def _dial(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        cable = socket(AF_INET)
        cable.setsockopt(SOL_SOCKET, SO_RCVBUF, WIDE)
        cable.setblocking(False)
        await asyncio.get_running_loop().sock_connect(cable, ("127.0.0.1", self.server.port))
        tls = ssl.create_default_context(cafile=self.server.facts["ca"])
        return await asyncio.open_connection(
            sock=cable, ssl=tls, server_hostname="127.0.0.1", limit=NARROW
        )

    async def _join(
        self, call: Call, robot: asyncio.StreamReader, server: asyncio.StreamReader
    ) -> None:
        pumps = [
            asyncio.create_task(self._pump(call, "D", robot)),
            asyncio.create_task(self._pump(call, "S", server)),
        ]
        for pump in pumps:
            self._pumps.add(pump)
            pump.add_done_callback(self._collect)
        try:
            await asyncio.wait(pumps, return_when="FIRST_COMPLETED")
            await asyncio.wait(pumps, timeout=LEAVE_S)
        finally:
            for pump in pumps:
                pump.cancel()
            for writer in call.ends.values():
                writer.transport.abort()
            await asyncio.wait(pumps)

    def _collect(self, pump: asyncio.Task[None]) -> None:
        """No cancellation of the connection can skip this."""
        self._pumps.discard(pump)
        if not pump.cancelled() and (error := pump.exception()) is not None:
            self.faults.append(f"{type(error).__name__}: {error}")

    async def _pump(self, call: Call, sender: str, reader: asyncio.StreamReader) -> None:
        writer = call.ends[sender]
        try:
            while True:
                op, payload = await read_frame(reader, masked=sender == "D")
                frames: Frames = [(op, payload)]
                if op == CLOSE:
                    call.closes[sender] = int.from_bytes(payload[:2])
                elif op in (TEXT, BINARY):
                    m = self._read(call, sender, op, payload)
                    frames = await self.plan.pass_on(call, sender, m, op, payload)
                    call.changed |= frames != [(op, payload)]
                try:
                    for item in frames:
                        writer.write(frame(*item, masked=sender == "D"))
                    await writer.drain()
                except (ConnectionError, ssl.SSLError):
                    if not call.server_leaves:  # Else its close is still to come.
                        raise
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError):
            pass
        finally:
            if sender == "S" or not call.server_leaves:  # Else `_join` ends the line.
                writer.close()

    def _read(self, call: Call, sender: str, op: int, payload: bytes) -> Message:
        try:
            return call.read(sender, op, payload)
        except (AssertionError, Outcome) as error:
            who = "robot" if sender == "D" else "server"
            raise AssertionError(f"the {who} broke the protocol: {error!r}") from None

    async def end(self) -> None:
        if self._tasks and any(call.server_leaves for call in self.calls):
            await asyncio.wait(self._tasks, timeout=LEAVE_S)
        for task in tuple(self._tasks):
            task.cancel()
        if left := self._tasks | self._pumps:
            await asyncio.wait(left)


async def read_frame(reader: asyncio.StreamReader, *, masked: bool) -> tuple[int, bytes]:
    """One frame of RFC 6455 as both sides have to send it: final, no extension, this mask."""
    first, second = await reader.readexactly(2)
    assert first & 0xF0 == 0x80 and bool(second & 0x80) is masked, "wrong frame header"
    size = second & 0x7F
    assert size < 127, "a message above every limit"
    if size == 126:
        size = int.from_bytes(await reader.readexactly(2))
    mask = await reader.readexactly(4) if masked else bytes(4)
    data = await reader.readexactly(size)
    return first & 15, bytes(byte ^ mask[at % 4] for at, byte in enumerate(data))


@asynccontextmanager
async def relaying(server: Server, plan: Plan | None = None) -> AsyncIterator[Relay]:
    """A port of its own on 127.0.0.1, with the identity of the server's certificate."""
    relay = Relay(server, plan or Plan())
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(server.facts["ca"], server.root / "server.key")
    door = socket(AF_INET)
    door.setsockopt(SOL_SOCKET, SO_RCVBUF, NARROW)  # Its connections inherit both.
    if sys.platform == "linux":
        door.setsockopt(IPPROTO_TCP, TCP_MAXSEG, SEGMENT)
    door.bind(("127.0.0.1", 0))
    listener = await asyncio.start_server(relay.serve, sock=door, ssl=tls, limit=NARROW)
    relay.authority = f"127.0.0.1:{door.getsockname()[1]}"
    try:
        yield relay
    finally:
        listener.close()
        await relay.end()
    assert not relay.faults, relay.faults


async def flood(call: Call, side: str) -> None:
    """Ten pings. One by one, because only the latest one needs an answer."""
    writer = call.ends[OTHER[side]]
    for _ in range(10):
        if not writer.transport.is_closing():
            writer.write(frame(PING, bytes(125), masked=side == "S"))
        await asyncio.sleep(0.000_5)


async def block(call: Call, side: str) -> float:
    """Stop reading `side` and fill the way towards us with its answers to pings.

    It is full when the last FILL rounds have left nothing more in the kernel. Linux shows the
    send buffer of `side` too, so there its writer is blocked for certain. Elsewhere we see only
    our own buffer, and FILL rounds are more than SO_SNDBUF of the server. Returns the start of
    the last round that added something: no write was blocked before that.
    """
    writer = call.ends[OTHER[side]]
    # The TLS layer of asyncio would still take half a megabyte, so the socket below it stops.
    writer.transport._ssl_protocol._transport.pause_reading()  # type: ignore[attr-defined]
    cable = writer.get_extra_info("socket")
    route = cable.getpeername()[1], cable.getsockname()[1]
    most, still, grew = 0, 0, monotonic()
    async with asyncio.timeout(FULL_S):
        # The side may give up its blocked write while we still make sure.
        while still < FILL and not writer.transport.is_closing():
            start = monotonic()
            await flood(call, side)
            if writer.transport.is_closing():
                break
            waiting = unread(cable.fileno()) + unsent(*route)
            still = still + 1 if 0 < waiting <= most else 0
            if waiting > most:
                most, grew = waiting, start
    assert most >= STUCK, "the connection ended before the way was full"
    return grew


def unread(descriptor: int) -> int:
    return int.from_bytes(ioctl(descriptor, FIONREAD, bytes(4)), sys.byteorder)


def unsent(source: int, target: int) -> int:
    """Bytes in the send buffer of the other process, by its port and ours. Zero if unknown."""
    if not CONNECTIONS.exists():
        return 0
    for line in CONNECTIONS.read_text().splitlines()[1:]:
        _, local, remote, _, queues, *_ = line.split()
        if (int(local[-4:], 16), int(remote[-4:], 16)) == (source, target):
            return int(queues.partition(":")[0], 16)
    return 0


async def until_cut(call: Call, side: str, within_s: float) -> float:
    """Seconds until `side` has given up the connection. Nobody reads what it still sends."""
    start = monotonic()
    while not call.ends[OTHER[side]].transport.is_closing():
        assert monotonic() - start < within_s, "the blocked side kept its connection"
        await flood(call, side)
    return monotonic() - start
