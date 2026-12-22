"""The bounded stream alone, on real socket pairs. The test plays the child."""

import asyncio
import os
import socket
import tracemalloc
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import nullcontext
from functools import wraps
from itertools import pairwise

import pytest
import pytest_asyncio

from mikrobi.runtime_workers.link import STEP_BYTES, Link, open_link

pytestmark = pytest.mark.asyncio
LARGE = bytes(range(256)) * 8_192  # 2 MiB, far beyond any socket buffer.


def descriptors() -> int:
    return len(os.listdir("/dev/fd"))


def registered() -> int:
    """Everything the loop watches, including its own wake-up pipe."""
    return len(asyncio.get_running_loop()._selector.get_map())  # type: ignore[attr-defined]


def bounded[**P](test: Callable[P, Awaitable[None]]) -> Callable[P, Awaitable[None]]:
    """A call that never ends must fail its test instead of stopping the run."""

    @wraps(test)
    async def run(*args: P.args, **kwargs: P.kwargs) -> None:
        async with asyncio.timeout(5):
            await test(*args, **kwargs)

    return run


async def passes(count: int = 5) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


@pytest_asyncio.fixture
async def pair() -> AsyncIterator[tuple[Link, socket.socket]]:
    link, child = open_link()
    child.setblocking(False)
    with child:
        yield link, child
    link.close()


async def read(child: socket.socket, size: int) -> bytes:
    return await asyncio.get_running_loop().sock_recv(child, size)


@bounded
async def test_receive_is_exact_until_the_end(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    child.sendall(b"abcdef")
    assert await link.receive(4) == b"abcd"  # Nothing beyond the size is taken.
    pending = asyncio.create_task(link.receive(5))
    await passes()
    assert not pending.done()
    child.sendall(b"gh")
    await passes()
    assert not pending.done()
    child.sendall(b"ijk")
    assert await pending == b"efghi"
    child.sendall(b"lm")
    child.close()
    assert await link.receive(2) == b"jk"
    with pytest.raises(ConnectionResetError, match="^link ended inside a read$"):
        await link.receive(3)  # Two bytes are half a frame, never data.
    assert await link.receive(2) == b"" and await link.receive(0) == b""


@bounded
async def test_stalled_child_holds_the_sender(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    first = asyncio.create_task(link.send(LARGE))
    second = asyncio.create_task(link.send(b"tail"))
    await passes(50)
    assert not first.done() and not second.done()
    got = bytearray()
    while len(got) < len(LARGE) + 4:
        assert not second.done() or len(got) + (1 << 20) > len(LARGE)
        got += await read(child, 65_536)
    await first
    await second
    assert bytes(got) == LARGE + b"tail"


@bounded
async def test_both_directions_at_once(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair

    async def echo() -> None:
        left = len(LARGE)
        while left:
            data = await read(child, 1_024)
            left -= len(data)
            await asyncio.get_running_loop().sock_sendall(child, data)

    async with asyncio.TaskGroup() as group:
        group.create_task(echo())
        group.create_task(link.send(LARGE))
        received = group.create_task(link.receive(len(LARGE)))
    assert received.result() == LARGE


@bounded
async def test_close_ends_both_directions_at_once(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    idle = registered(), descriptors()
    sending = asyncio.create_task(link.send(LARGE))
    child.sendall(b"par")
    receiving = asyncio.create_task(link.receive(9))
    await passes()
    assert registered() == idle[0] + 1  # One entry for both events of one descriptor.
    link.close()
    assert (registered(), descriptors()) == (idle[0], idle[1] - 1)
    link.close()
    assert await receiving == b""  # Undelivered bytes are dropped.
    with pytest.raises(OSError, match="^link closed$"):
        await sending
    with pytest.raises(OSError, match="^link closed$"):
        await link.send(b"secret")
    assert await link.receive(1) == b""
    while await read(child, 1 << 20):
        pass  # The child reads what the kernel had taken, then the end.


@bounded
async def test_closed_number_is_never_touched_again(pair: tuple[Link, socket.socket]) -> None:
    link, _ = pair
    receiving = asyncio.create_task(link.receive(1))
    await passes()
    assert link._sock
    number = link._sock.fileno()
    link.close()
    reader, writer = socket.socketpair()  # Reuses the lowest free number.
    with reader, writer:
        assert number in (reader.fileno(), writer.fileno())
        woken = asyncio.Event()
        asyncio.get_running_loop().add_reader(number, woken.set)
        await receiving
        (writer if number == reader.fileno() else reader).sendall(b"x")
        await asyncio.wait_for(woken.wait(), 5)
        asyncio.get_running_loop().remove_reader(number)


async def test_cancelled_calls_keep_the_stream_whole(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    idle = registered()
    receiving = asyncio.create_task(link.receive(4))
    child.sendall(b"ab")
    await passes()
    receiving.cancel()
    await asyncio.wait([receiving])
    assert receiving.cancelled() and registered() == idle
    child.sendall(b"cd")
    assert await link.receive(4) == b"abcd"

    torn = asyncio.create_task(link.send(LARGE))
    waiting = asyncio.create_task(link.send(b"later"))
    await passes()
    waiting.cancel()
    await passes()
    assert waiting.cancelled() and link._sock  # It had not written anything.
    torn.cancel()
    await asyncio.wait([torn])
    assert torn.cancelled() and registered() == idle and link._sock is None
    with pytest.raises(OSError):
        await link.send(b"after half a frame")


async def test_send_cancelled_before_its_first_byte_keeps_the_link(
    pair: tuple[Link, socket.socket],
) -> None:
    link, child = pair
    assert link._sock
    filled = 0
    with pytest.raises(BlockingIOError):
        while True:
            filled += link._sock.send(bytes(1_024))
    sending = asyncio.create_task(link.send(b"never"))
    await passes()
    sending.cancel()
    await asyncio.wait([sending])
    while filled:
        filled -= len(await read(child, filled))
    await link.send(b"next")
    assert await read(child, 99) == b"next"


async def test_churn_leaves_nothing_behind() -> None:
    idle = registered(), descriptors()
    for i in range(120):
        link, child = open_link()
        tasks = [asyncio.create_task(link.receive(9)), asyncio.create_task(link.send(LARGE))]
        await passes(i % 4)
        if i % 3:
            for task in tasks:
                task.cancel()
        if i % 2:
            child.close()
        link.finish() if i % 5 else link.close()
        await asyncio.wait(tasks)
        assert all(task.cancelled() or task.exception() or task.result() == b"" for task in tasks)
        link.close()
        child.close()
        assert (registered(), descriptors()) == idle


async def test_finish_keeps_the_last_words(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    idle = descriptors()
    await link.send(b"unread")  # Linux then reports a reset after the last bytes.
    receiving = asyncio.create_task(link.receive(3))
    await passes()
    child.sendall(b"last words")
    child.close()
    link.finish()
    assert descriptors() == idle - 2
    assert await receiving == b"las" and await link.receive(7) == b"t words"
    assert await link.receive(1) == b""
    with pytest.raises(OSError):
        await link.send(b"x")


async def test_finish_does_not_wait_for_an_open_peer(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    child.sendall(b"x")
    link.finish()
    assert await link.receive(1) == b"x"


async def test_finish_is_bounded(
    pair: tuple[Link, socket.socket], monkeypatch: pytest.MonkeyPatch
) -> None:
    link, child = pair
    monkeypatch.setattr("mikrobi.runtime_workers.link.TAIL_BYTES", 4)
    child.sendall(bytes(5))
    link.finish()
    assert not link._unread
    with pytest.raises(ConnectionResetError):  # Never a silent cut.
        await link.receive(4)
    assert await link.receive(4) == b""


async def test_pending_receive_keeps_the_tail(
    pair: tuple[Link, socket.socket], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound is for what nobody asked for, not for what a receive already holds."""
    link, child = pair
    monkeypatch.setattr("mikrobi.runtime_workers.link.TAIL_BYTES", 4)
    receiving = asyncio.create_task(link.receive(12))
    child.sendall(b"12345678")
    await passes()
    assert len(link._unread) == 8
    child.sendall(b"last")
    child.close()
    link.finish()
    assert await receiving == b"12345678last"


@pytest.mark.parametrize("held", [4, 5])
@pytest.mark.parametrize("exits", ["after the cancel", "before the cancel"])
async def test_cancelled_receive_leaves_a_bounded_tail(
    pair: tuple[Link, socket.socket], monkeypatch: pytest.MonkeyPatch, exits: str, held: int
) -> None:
    """Once nobody waits for them, the bytes of a cancelled receive are tail as well."""
    link, child = pair
    monkeypatch.setattr("mikrobi.runtime_workers.link.TAIL_BYTES", 4)
    receiving = asyncio.create_task(link.receive(9))
    child.sendall(b"12345"[: held - 1])
    await passes()
    child.sendall(b"!")
    child.close()
    if exits == "before the cancel":
        link.finish()
    receiving.cancel()
    await asyncio.wait([receiving])
    assert receiving.cancelled()
    if exits == "after the cancel":
        link.finish()
    if held == 4:
        assert await link.receive(4) == b"123!"
    else:
        assert not link._unread
        with pytest.raises(ConnectionResetError):
            await link.receive(4)
    assert await link.receive(4) == b""


async def test_small_receive_takes_no_tail_beyond_the_bound(
    pair: tuple[Link, socket.socket], monkeypatch: pytest.MonkeyPatch
) -> None:
    link, child = pair
    monkeypatch.setattr("mikrobi.runtime_workers.link.TAIL_BYTES", 4)
    first = asyncio.create_task(link.receive(9))
    child.sendall(b"12345678")
    await passes()
    first.cancel()
    await asyncio.wait([first])
    second = asyncio.create_task(link.receive(2))
    await asyncio.sleep(0)
    link.finish()  # Six bytes beyond the pending read.
    with pytest.raises(ConnectionResetError):
        await second
    assert not link._unread


class Resetting:
    """Linux, when the child left our bytes unread: its data first, then one reset."""

    def __init__(self, sock: socket.socket, error: type[OSError] = ConnectionResetError) -> None:
        self._sock = sock
        self._error: type[OSError] | None = error

    def recv(self, size: int) -> bytes:
        data = self._sock.recv(size)
        if not data and self._error:
            error, self._error = self._error, None
            raise error
        return data

    def send(self, data: bytes) -> int:
        raise ConnectionResetError

    def fileno(self) -> int:
        return self._sock.fileno()

    def close(self) -> None:
        self._sock.close()


@pytest.mark.parametrize("live", [False, True])
async def test_reset_is_an_end(pair: tuple[Link, socket.socket], live: bool) -> None:
    link, child = pair
    link._sock = Resetting(link._sock)  # type: ignore[assignment, arg-type]
    child.sendall(b"words")
    child.close()
    if not live:
        link.finish()
    assert await link.receive(5) == b"words"
    assert await link.receive(1) == b""
    with pytest.raises(ConnectionResetError):
        await link.send(b"x")


async def test_other_errors_are_no_end(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    link._sock = Resetting(link._sock, ConnectionAbortedError)  # type: ignore[assignment, arg-type]
    child.close()
    with pytest.raises(ConnectionAbortedError):
        await link.receive(1)


async def test_failed_read_of_the_tail_still_ends_the_link(
    pair: tuple[Link, socket.socket],
) -> None:
    link, child = pair
    link._sock = Resetting(link._sock, ConnectionAbortedError)  # type: ignore[assignment, arg-type]
    child.sendall(b"words")
    child.close()
    link.finish()
    assert link._sock is None and not link._unread
    with pytest.raises(ConnectionResetError):
        await link.receive(5)


@pytest.mark.parametrize("extra", [0, 1])
async def test_tail_counts_beyond_the_pending_receive(
    pair: tuple[Link, socket.socket], monkeypatch: pytest.MonkeyPatch, extra: int
) -> None:
    """The frame of the receiver is still in the socket when the child is reaped."""
    monkeypatch.setattr("mikrobi.runtime_workers.link.TAIL_BYTES", 8)
    link, child = pair
    pending = asyncio.create_task(link.receive(4))
    await asyncio.sleep(0)
    child.sendall(b"last" + b"kept" * 2 + b"!" * extra)
    child.close()
    link.finish()
    if extra:
        with pytest.raises(ConnectionResetError):
            await pending
    else:
        assert await pending == b"last" and await link.receive(8) == b"kept" * 2


async def test_frame_is_copied_once(pair: tuple[Link, socket.socket]) -> None:
    link, _ = pair
    size = 1 << 18
    link._unread = bytearray(size + 1)
    tracemalloc.start()
    try:
        assert len(await link.receive(size)) == size
        assert size <= tracemalloc.get_traced_memory()[1] < size * 3 // 2
    finally:
        tracemalloc.stop()
    assert link._unread == bytes(1)


async def test_dead_fence_gets_nothing(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    live = True
    link.bind(lambda: live)
    child.sendall(b"answer")
    child.close()
    link.finish()
    assert await link.receive(3) == b"ans"
    live = False
    assert await link.receive(3) == b"" and not link._unread


class Endless:
    """A child on another core: always more to read, always room to write, or a little of it."""

    def __init__(self, most: int = 1 << 30) -> None:
        self.steps: list[int] = []
        self._most = most

    def recv(self, size: int) -> bytes:
        self.steps.append(size)
        assert len(self.steps) < 1_000, "the loop never got its turn"
        return bytes(min(size, self._most))

    def send(self, data: bytes) -> int:
        return len(self.recv(len(data)))

    def fileno(self) -> int:
        return 1 << 20  # Never registered, never open.

    def close(self) -> None:
        pass


@pytest.mark.parametrize("size", [1, 5, STEP_BYTES, 16 * STEP_BYTES])
@pytest.mark.parametrize("sends", [False, True])
@pytest.mark.parametrize("most", [1, 1 << 30])
async def test_busy_child_cannot_hold_the_loop(size: int, sends: bool, most: int) -> None:
    link, child = open_link()
    assert link._sock
    link._sock.close()
    child.close()
    peer = Endless(most)
    link._sock = peer  # type: ignore[assignment]
    seen: list[int] = []
    loop = asyncio.get_running_loop()

    async def use() -> None:
        while link._sock:
            await (link.send(bytes(size)) if sends else link.receive(size))

    def other() -> None:
        """Any timer, fence or other session on the loop."""
        seen.append(len(peer.steps))
        if len(seen) == 50:
            link.close()
        else:
            loop.call_soon(other)

    loop.call_soon(other)
    with pytest.raises(OSError) if sends else nullcontext():
        await use()
    assert max(b - a for a, b in pairwise(seen)) == 1 and max(peer.steps) <= STEP_BYTES


async def test_second_receiver_is_refused(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    first = asyncio.create_task(link.receive(1))
    await passes()
    with pytest.raises(RuntimeError):
        await link.receive(1)
    child.sendall(b"a")
    assert await first == b"a"


async def test_no_content_in_reprs_or_errors(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    child.sendall(b"synthetic speech")
    await link.receive(2)
    child.close()
    with pytest.raises(OSError) as caught:
        for _ in range(3):
            await link.send(b"synthetic key")
    assert "synthetic" not in repr(caught.value) + repr(link) + str(caught.value.args)


async def test_both_ends_are_close_on_exec(pair: tuple[Link, socket.socket]) -> None:
    link, child = pair
    assert link._sock and not link._sock.get_inheritable() and not child.get_inheritable()
