"""One upgraded TLS connection as the Socket port of SV-006.

Pre: `request` waits for its answer on an open TLS transport and has no body.
Order: start(response) once, which writes the 101 and takes the transport over in the same
loop step. Then one reader and one writer.

Invariants
    A message is written whole or not at all, and only while nothing waits in front of it.
    Send returns when the kernel has taken it, except for the last frame in the TLS layer.
    At most INBOX messages wait for the reader. Beyond that the socket is not read, so the
    peer's own TCP window stops it. The bytes behind are at most 512 KiB, which the TLS
    layer may hand over at once: what it held back plus one read.
    Pings are answered here. They reach neither the reader nor the session.
    A second answer to a ping never queues behind a peer that does not read.
    After abort nothing is written, and both waiters end in the same loop pass.
    An idle peer is given its keepalive windows in full.
"""

from asyncio import BaseTransport, Future, Protocol, Transport, get_running_loop
from collections import deque
from collections.abc import Callable
from socket import SO_SNDBUF, SOL_SOCKET

from aiohttp.web import BaseRequest

from addon.v1.frames import Frames, Op, encode
from mikrobi.adapters.v1.control import ControlError
from mikrobi.sessions.core.ports import Clock, Effect, Frame, wait_until

INBOX = 32
PASS_FRAMES = 64  # A flood of tiny frames gives the loop back after this many.
SEND_BUFFER = 16_384  # A few seconds of speech. The device's reports pace the rest.
IDLE_US = 20_000_000
PONG_US = 10_000_000


class RawText(bytes):
    """A text message that is not UTF-8. The reader passes it on as undecoded text."""


def _message(op: Op, payload: bytes) -> Frame:
    if op is Op.BINARY:
        return payload
    try:
        return payload.decode()
    except UnicodeDecodeError:
        return RawText(payload)


class Link(Protocol):
    def __init__(self, request: BaseRequest, clock: Clock) -> None:
        transport = request.transport
        if transport is None or transport.is_closing():
            raise ConnectionError
        self._transport: Transport = transport
        self._before = request.protocol
        self._clock = clock
        self._frames = Frames()
        self._inbox: deque[Frame] = deque()
        self._waiters: set[Future[None]] = set()
        self._started = False  # The 101 is out. Before it no frame may be written.
        self._over = False  # Closed by us. Nothing may pass any more.
        self._ended = False  # No further input. What has arrived is still read.
        self._stuck = False  # The peer does not take what was written.
        self._held = False  # The peer is not read.
        self._scheduled = False
        self._heard = 0
        self._ping = 0
        self._ponged = 0
        self.violated: Callable[[ControlError], None] = lambda error: self.abort(error.close)
        """A breach of the framing. The owner says why and aborts."""
        self.peak = 0
        self.peak_bytes = 0

    def start(self, response: bytes) -> None:
        self._transport.get_extra_info("socket").setsockopt(SOL_SOCKET, SO_SNDBUF, SEND_BUFFER)
        self._transport.set_write_buffer_limits(high=1, low=0)
        # The TLS layer hides 64 KiB in the transport below it. Without this a blocked peer
        # would look like a reading one for many seconds. asyncio has no public way in.
        below = getattr(self._transport, "_ssl_protocol", None)
        if below is not None:
            below._transport.set_write_buffer_limits(high=0)
        self._transport.write(response)
        self._started = True
        self._transport.set_protocol(self)
        self._heard = self._clock.now

    # Transport events

    def data_received(self, data: bytes) -> None:
        if self._over or self._ended:
            return
        self._heard = self._clock.now
        self._frames.feed(data)
        self.peak_bytes = max(self.peak_bytes, self._frames.buffered)
        self._parse()

    def pause_writing(self) -> None:
        self._stuck = True

    def resume_writing(self) -> None:
        self._stuck = False
        self._wake()

    def connection_lost(self, error: Exception | None) -> None:
        self._ended = True
        self._stuck = False
        self._wake()
        self._before.connection_lost(error)

    def connection_made(self, transport: BaseTransport) -> None:
        raise RuntimeError("the connection was made before the upgrade")

    # Input

    def _parse(self) -> None:
        try:
            for _ in range(PASS_FRAMES):
                if self._over or self._ended or len(self._inbox) >= INBOX:
                    break
                if (frame := self._frames.next()) is None:
                    self._hold(False)
                    return
                self._take(*frame)
            else:
                self._later()
        except ControlError as error:
            self._ended = True
            self.violated(error)
            return
        if not (self._over or self._ended):
            self._hold(True)

    def _later(self) -> None:
        if not self._scheduled:
            self._scheduled = True
            get_running_loop().call_soon(self._again)

    def _again(self) -> None:
        self._scheduled = False
        if not (self._over or self._ended):
            self._parse()

    def _hold(self, held: bool) -> None:
        if held is not self._held:
            self._held = held
            if held:
                self._transport.pause_reading()
            else:
                self._heard = self._clock.now  # We were the slow side.
                self._transport.resume_reading()

    def _take(self, op: Op, payload: bytes) -> None:
        match op:
            case Op.PING:
                if not self._stuck:
                    self._transport.write(encode(Op.PONG, payload))
            case Op.PONG:
                if payload == self._ping.to_bytes(4):
                    self._ponged = self._ping
            case Op.CLOSE:
                if len(payload) == 1:
                    raise ControlError()
                self._ended = True
                self._goodbye(payload[:2])
                self._wake()
            case _:
                self._inbox.append(_message(op, payload))
                self.peak = max(self.peak, len(self._inbox))
                self._wake()

    @property
    def waiting(self) -> bool:
        return bool(self._inbox) and not self._over

    @property
    def over(self) -> bool:
        """The reader will get nothing more."""
        return self._over or (self._ended and not self._inbox)

    async def receive(self) -> Frame:
        while not self._inbox and not self.over:
            await self.changed()
        if self.over:
            raise EOFError
        frame = self._inbox.popleft()
        if self._held and len(self._inbox) <= INBOX // 2:
            self._later()
        return frame

    async def changed(self) -> None:
        """Return after the next message, wake(), resumed write or end."""
        waiter: Future[None] = get_running_loop().create_future()
        self._waiters.add(waiter)
        try:
            await waiter
        finally:
            self._waiters.discard(waiter)

    def _wake(self) -> None:
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)

    wake = _wake

    # Output

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        await self._writable()
        if not allowed():
            raise ConnectionError
        text = isinstance(frame, str)
        payload = frame.encode() if isinstance(frame, str) else frame
        self._transport.write(encode(Op.TEXT if text else Op.BINARY, payload))
        committed()
        await self._writable()

    async def _writable(self) -> None:
        while self._stuck and not (self._over or self._ended):
            await self.changed()
        if self._over or self._transport.is_closing():
            raise ConnectionError

    def last(self, message: str) -> None:
        """The fatal error in front of the close, at best effort (ERR-1)."""
        if self._started and not (self._over or self._stuck or self._transport.is_closing()):
            self._transport.write(encode(Op.TEXT, message.encode()))

    def abort(self, code: int) -> None:
        if self._over:
            return
        self._over = True
        self._inbox.clear()
        self._wake()
        self._goodbye(code.to_bytes(2))

    def _goodbye(self, code: bytes) -> None:
        """Close in order, unless something of an ended turn still waits for a blocked peer."""
        if self._transport.is_closing():
            return
        if self._stuck or not self._started:
            self._transport.abort()
            return
        self._transport.write(encode(Op.CLOSE, code))
        if self._stuck:
            self._transport.abort()
            return
        # Unread input would turn the close into a reset, which can overtake the last frames.
        self._transport.resume_reading()
        self._transport.close()

    # Keepalive

    async def keepalive(self, expired: Callable[[], None]) -> None:
        """Ping after IDLE_US of silence. Without the pong within PONG_US the peer is gone."""
        while not self.over:
            idle_since = self._heard
            await wait_until(self._clock, idle_since + IDLE_US)
            if self._held:
                self._heard = self._clock.now
            if self.over or self._heard != idle_since:
                continue
            self._ping += 1
            if not self._transport.is_closing():
                self._transport.write(encode(Op.PING, self._ping.to_bytes(4)))
            await wait_until(self._clock, self._clock.now + PONG_US)
            if self._ponged != self._ping and not (self._held or self.over):
                expired()
                return
