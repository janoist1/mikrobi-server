"""One private byte stream between the session loop and one contained child."""

import socket
from asyncio import CancelledError, Event, Lock, get_running_loop, sleep
from collections.abc import Callable
from typing import Protocol

from mikrobi.sessions.core.ports import Effect

# More than any kernel socket buffer, so only a broken child can reach it.
TAIL_BYTES = 1 << 20
# The most that one step of the loop moves through the socket.
STEP_BYTES = 1 << 16


class Pipe(Protocol):
    """The child's end, a connected blocking stream socket."""

    def recv(self, size: int, /) -> bytes:
        """Return at most size bytes, or none at the end of the stream."""
        ...

    def sendall(self, data: bytes, /) -> None:
        """Write everything or raise OSError."""
        ...


type LinkedWork = Callable[[Pipe], None]


class Link:
    """The parent's end. Pre: owner loop only, one receiver at a time.

    Inv: no write buffer. A send holds its caller until the kernel took every
    byte, and a receive reads no byte beyond its size. So a stalled child costs
    one kernel buffer. Every call gives the loop a pass, and one more after each
    socket call of at most STEP_BYTES, however little it moved, so a child that
    floods, drains or trickles cannot hold it. The last step of a receive also
    copies its whole frame once, so the caller's size bounds that step. No byte
    reaches a repr or an exception.
    Post: close and finish free the descriptor in the calling step and wake
    every waiter. Nothing is registered with the loop outside a waiting call.
    """

    def __init__(self, sock: socket.socket) -> None:
        sock.setblocking(False)
        self._sock: socket.socket | None = sock
        self._loop = get_running_loop()
        self._sending = Lock()
        self._wanted: int | None = None  # The size of the pending receive.
        self._waiting: set[Event] = set()
        # Left over from a cancelled receive or a child that exited.
        self._unread = bytearray()
        self._torn = False
        self._live: Callable[[], bool] = lambda: True

    def bind(self, live: Callable[[], bool]) -> None:
        """Deliver only while the holder's fence is live, also after the child exited."""
        self._live = live

    async def send(self, data: bytes) -> None:
        """Write all bytes in order, or raise OSError. Cancelling a torn write closes the link."""
        async with self._sending:
            rest = memoryview(data)
            try:
                await sleep(0)
                while rest:
                    if self._sock is None:
                        raise ConnectionResetError("link closed")
                    try:
                        rest = rest[self._sock.send(rest[:STEP_BYTES]) :]
                    except BlockingIOError:
                        await self._ready(self._loop.add_writer, self._loop.remove_writer)
                    else:
                        if rest:
                            await sleep(0)
            except CancelledError:
                if len(rest) < len(data):
                    self.close()
                raise

    async def receive(self, size: int) -> bytes:
        """Return exactly size bytes, or b"" if the stream ended before the first of them.

        An end after some of them raises ConnectionResetError and drops them. A
        link closed from this side, or whose fence is no longer live, returns b"".
        The end proves no success: the child may have crashed, or still run.
        Whole reads made before its exit was seen are delivered, so publish a
        result that needs a successful worker only after the lease's join.
        A cancelled receive keeps what it already read for the next one.
        """
        if self._wanted is not None:
            raise RuntimeError("link already has a receiver")
        self._wanted = size
        try:
            await sleep(0)
            while (missing := size - len(self._unread)) > 0 and self._sock is not None:
                try:
                    if not self._read(min(missing, STEP_BYTES)):
                        break
                except BlockingIOError:
                    await self._ready(self._loop.add_reader, self._loop.remove_reader)
                else:
                    if len(self._unread) < size:
                        await sleep(0)
        except CancelledError:
            if self._sock is None and len(self._unread) > TAIL_BYTES:
                self._tear()  # Nobody waits for these bytes any more.
            raise
        finally:
            self._wanted = None
        if not self._live():
            self.close()
        if len(self._unread) < size and (self._unread or self._torn):
            self._unread.clear()
            self._torn = False
            raise ConnectionResetError("link ended inside a read")
        with memoryview(self._unread)[:size] as frame:
            data = bytes(frame)
        del self._unread[:size]
        return data

    def _read(self, size: int) -> int:
        assert self._sock is not None
        try:
            data = self._sock.recv(size)
        except ConnectionResetError:
            return 0  # On Linux a peer that left bytes unread resets instead of ending.
        self._unread += data
        return len(data)

    async def _ready(
        self, add: Callable[[int, Effect], object], remove: Callable[[int], object]
    ) -> None:
        assert self._sock is not None
        woken = Event()
        self._waiting.add(woken)
        add(self._sock.fileno(), woken.set)
        try:
            await woken.wait()
        finally:
            self._waiting.discard(woken)
            if self._sock is not None:  # Otherwise the number may belong to someone else.
                remove(self._sock.fileno())

    def close(self) -> None:
        """End both directions now and drop what was not delivered."""
        self._unread.clear()
        self._torn = False
        self._release()

    def finish(self) -> None:
        """The child succeeded and was reaped. Keep its last words and free the descriptor.

        More than TAIL_BYTES beyond a pending read cannot be kept whole. Then
        nothing is, and the next receive raises, as after a failed read. What a
        cancelled receive left counts as well.
        """
        left = TAIL_BYTES + 1 + (self._wanted or 0) - len(self._unread)
        try:
            while left > 0 and self._sock is not None and (size := self._read(left)):
                left -= size
        except BlockingIOError:
            pass
        except OSError:
            left = 0  # What is missing is unknown. The caller still has to release the lease.
        self._release()
        if left <= 0:
            self._tear()

    def _tear(self) -> None:
        self.close()
        self._torn = True

    def _release(self) -> None:
        if self._sock is None:
            return
        self._loop.remove_reader(self._sock.fileno())
        self._loop.remove_writer(self._sock.fileno())
        self._sock.close()
        self._sock = None
        for woken in self._waiting:
            woken.set()


def open_link() -> tuple[Link, socket.socket]:
    """A fresh pair, close-on-exec at both ends. The caller owns the child's end."""
    ours, theirs = socket.socketpair()
    return Link(ours), theirs
