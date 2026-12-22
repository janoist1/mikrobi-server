"""One private byte stream between the session loop and one contained child."""

import socket
from asyncio import CancelledError, Event, Lock, get_running_loop
from collections.abc import Callable
from typing import Protocol

from mikrobi.sessions.core.ports import Effect

# More than any kernel socket buffer, so only a broken child can reach it.
TAIL_BYTES = 1 << 20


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
    one kernel buffer. No byte reaches a repr or an exception.
    Post: close and finish free the descriptor in the calling step and wake
    every waiter. Nothing is registered with the loop outside a waiting call.
    """

    def __init__(self, sock: socket.socket) -> None:
        sock.setblocking(False)
        self._sock: socket.socket | None = sock
        self._loop = get_running_loop()
        self._sending = Lock()
        self._receiving = False
        self._waiting: set[Event] = set()
        # Left over from a cancelled receive or a child that exited.
        self._unread = bytearray()

    async def send(self, data: bytes) -> None:
        """Write all bytes in order, or raise OSError. Cancelling a torn write closes the link."""
        async with self._sending:
            rest = memoryview(data)
            try:
                while rest:
                    if self._sock is None:
                        raise ConnectionResetError("link closed")
                    try:
                        rest = rest[self._sock.send(rest) :]
                    except BlockingIOError:
                        await self._ready(self._loop.add_writer, self._loop.remove_writer)
            except CancelledError:
                if len(rest) < len(data):
                    self.close()
                raise

    async def receive(self, size: int) -> bytes:
        """Return exactly size bytes. Return fewer only at the end of the stream.

        A cancelled receive keeps what it already read for the next one.
        """
        if self._receiving:
            raise RuntimeError("link already has a receiver")
        self._receiving = True
        try:
            while (missing := size - len(self._unread)) > 0 and self._sock is not None:
                try:
                    if not self._read(missing):
                        break
                except BlockingIOError:
                    await self._ready(self._loop.add_reader, self._loop.remove_reader)
        finally:
            self._receiving = False
        data = bytes(self._unread[:size])
        del self._unread[:size]
        return data

    def _read(self, size: int) -> bool:
        assert self._sock is not None
        try:
            data = self._sock.recv(size)
        except ConnectionError:
            return False  # A peer that left bytes unread resets instead of ending.
        self._unread += data
        return bool(data)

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
        self._release()

    def finish(self) -> None:
        """The child was reaped. Keep its last words and free the descriptor."""
        try:
            while self._sock is not None and len(self._unread) < TAIL_BYTES:
                if not self._read(TAIL_BYTES):
                    break
        except BlockingIOError:
            pass
        self._release()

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
