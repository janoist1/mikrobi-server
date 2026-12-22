"""Data channel and warm hook with real child processes, outside the process-denying pytest.

Run with `python -B -m tests.sv_052.native_link`. Every work function runs in the child.
"""

import asyncio
import os
import signal
import socket
import stat
import sys
import time
from asyncio import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from statistics import median
from typing import Any
from unittest.mock import patch

from mikrobi.runtime_workers import process
from mikrobi.runtime_workers.link import LinkedWork, Pipe
from mikrobi.runtime_workers.pool import LinkedLease, Workers
from mikrobi.sessions.core.session import Session
from tests.sv_006.test_session import Peer, make, waiting

ROOT = str(Path(__file__).parents[2])
KEY = b"synthetic-key-0123456789"
FRAME = 640
FRAMES = 500
READY: list[bytes] = []


class RealClock:
    def __init__(self) -> None:
        self._start = time.monotonic_ns()

    @property
    def now(self) -> int:
        return (time.monotonic_ns() - self._start) // 1_000

    async def delay(self, us: int) -> None:
        await asyncio.sleep(us / 1_000_000)


# Work and hooks of the child.
def read(pipe: Pipe, size: int) -> bytes:
    data = b""
    while len(data) < size and (part := pipe.recv(size - len(data))):
        data += part
    return data


def partials(pipe: Pipe) -> None:
    """Like a recognizer: one partial per ten frames while audio still arrives."""
    count = 0
    while len(read(pipe, FRAME)) == FRAME:
        count += 1
        if count % 10 == 0:
            pipe.sendall(count.to_bytes(4, "big"))


def slow(pipe: Pipe) -> None:
    while pipe.recv(4_096):
        time.sleep(0.0005)


def silent(pipe: Pipe) -> None:
    signal.pause()


def stubborn(pipe: Pipe) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    pipe.sendall(b"!")
    while True:
        signal.pause()


def quits(pipe: Pipe) -> None:
    read(pipe, 4)
    pipe.sendall(b"half a fra")
    os._exit(3)


def last_words(pipe: Pipe) -> None:
    pipe.sendall(b"final result")


def inventory(pipe: Pipe) -> None:
    """Report sockets beyond stdin, then arguments and environment, then wait for the end."""
    found = 0
    for name in os.listdir("/dev/fd"):
        try:
            found += int(name) > 2 and stat.S_ISSOCK(os.fstat(int(name)).st_mode)
        except OSError:
            pass  # The descriptor of the listing itself.
    assert isinstance(pipe, socket.socket) and not pipe.get_inheritable()
    text = f"{found} {sys.argv[1:]} {sorted(os.environ)}".encode()
    pipe.sendall(len(text).to_bytes(4, "big") + text)
    read(pipe, 1 << 30)


def load() -> None:
    READY.append(b"warm")


def loaded(pipe: Pipe) -> None:
    pipe.sendall(b"".join(READY))


def load_fails() -> None:
    raise ImportError(KEY.decode())


def load_exits() -> None:
    os._exit(0)


def load_hangs() -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.pause()


launch = asyncio.create_subprocess_exec


async def launch_here(*args: str, **kwargs: Any) -> subprocess.Process:
    """The same child, except that it may import this module despite `-I`."""
    assert args[1:5] == ("-I", "-B", "-m", "mikrobi.runtime_workers.child")
    assert kwargs["env"] == {} and len(kwargs["pass_fds"]) == 1
    code = f"import sys; sys.path[:0] = [{ROOT!r}, {ROOT + '/src'!r}]\n"
    code += "from mikrobi.runtime_workers.child import main; main()"
    return await launch(args[0], "-I", "-B", "-c", code, *args[5:], **kwargs)


def descriptors() -> int:
    return len(os.listdir("/dev/fd"))


def device(pool: Workers) -> Session:
    clock: Any = pool.clock  # Real time in place of the virtual test clock.
    return make(Peer(), clock)


async def turn_lease(pool: Workers, session: Session, turn: int, work: LinkedWork) -> LinkedLease:
    fence = session.start(turn, waiting, "stop")
    await asyncio.sleep(0)
    lease = pool.bind_linked(session).try_acquire(fence, pool.clock.now + 30_000_000, work)
    assert lease
    return lease


async def refilled(pool: Workers, lease: LinkedLease) -> None:
    async with asyncio.timeout(10):
        await lease._released.wait()
        await asyncio.gather(*pool._warming)
    assert pool.usage == (0, 0) and pool._idle


async def test_partials_while_streaming() -> str:
    async with Workers(RealClock(), linked=partials) as pool:
        session = device(pool)
        async with session.open():
            lease = await turn_lease(pool, session, 1, partials)
            early = 0

            async def results() -> int:
                nonlocal early
                count = 0
                while part := await lease.link.receive(4):
                    count = int.from_bytes(part, "big")
                    early += not sent.is_set()
                    if count == FRAMES:
                        break
                return count

            sent = asyncio.Event()
            async with asyncio.TaskGroup() as group:
                receiving = group.create_task(results())
                for _ in range(FRAMES):
                    await lease.link.send(bytes(FRAME))
                    await asyncio.sleep(0.0005)
                sent.set()
            assert receiving.result() == FRAMES and early > FRAMES // 20
            return f"{FRAMES} frames, {early} of {FRAMES // 10} partials before the last frame"


async def test_slow_reader_holds_the_sender() -> str:
    async with Workers(RealClock(), linked=slow) as pool:
        session = device(pool)
        async with session.open():
            lease = await turn_lease(pool, session, 1, slow)
            sent = 0
            try:
                async with asyncio.timeout(0.3):
                    while True:
                        await lease.link.send(bytes(FRAME))
                        sent += FRAME
            except TimeoutError:
                pass
            rate = 4_096 / 0.0005 * 0.3
            assert 0 < sent < rate + (1 << 20)  # What the child read plus one kernel buffer.
            return f"{sent} bytes accepted in 300 ms"


async def ends_with(work: LinkedWork, first: int) -> list[int]:
    """Fence a hanging child in every turn. Its receiver, link and process must all end."""
    took: list[int] = []
    clock = RealClock()
    async with Workers(clock, linked=work) as pool:
        session = device(pool)
        async with session.open():
            idle = 0
            for turn in range(1, 111):
                lease = await turn_lease(pool, session, turn, work)
                await lease.link.send(KEY)
                assert len(await lease.link.receive(first)) == first
                pending = asyncio.create_task(lease.link.receive(1))
                await asyncio.sleep(0)
                assert lease._child and session.peer_cancel(lease._fence, "ack")
                assert lease.link._sock is None  # In the step of the fence.
                assert await pending == b"" and await session.settled()
                start = session.trace.markers["server_abort_received"]
                stop = session.trace.markers["server_abort_local_work_stopped"]
                assert (
                    start is not None
                    and stop is not None
                    and not session.trace.counters.get("timeouts")
                )
                took.append(stop - start)
                await refilled(pool, lease)
                idle = idle or descriptors()
                assert descriptors() == idle
    return sorted(took)


async def test_fenced_children() -> str:
    lines = []
    for work, first in ((silent, 0), (stubborn, 1)):
        took = await ends_with(work, first)
        assert took[-1] <= 100_000
        lines.append(f"{work.__name__} n={len(took)} p50={median(took)} max={took[-1]} us")
    return ", ".join(lines)


async def test_child_that_quits() -> str:
    async with Workers(RealClock(), linked=quits) as pool:
        session = device(pool)
        async with session.open():
            lease = await turn_lease(pool, session, 1, quits)
            pending = asyncio.create_task(lease.link.receive(99))
            await lease.link.send(b"go!!")
            assert await pending in (b"half a fra", b"")  # Then the crash fences the turn.
            await refilled(pool, lease)
            assert not session.live(lease._fence) and lease.link._sock is None
            assert session.trace.counters.get("timeouts", 0) == 0
    return "turn failed, slot refilled"


async def test_last_words() -> str:
    async with Workers(RealClock(), linked=last_words) as pool:
        session = device(pool)
        async with session.open():
            lease = await turn_lease(pool, session, 1, last_words)
            await lease.join()
            assert await lease.link.receive(99) == b"final result"
            assert session.live(lease._fence)
    return "read after exit"


async def test_two_slots_inherit_nothing() -> str:
    async with Workers(RealClock(), linked=inventory, child_slots=2) as pool:
        session = device(pool)
        other = device(pool)
        async with session.open(), other.open():
            leases = [await turn_lease(pool, s, 1, inventory) for s in (session, other)]
            for lease in leases:
                await lease.link.send(KEY)
                size = int.from_bytes(await lease.link.receive(4), "big")
                report = (await lease.link.receive(size)).decode()
                assert report.startswith(f"1 ['{__name__}', 'inventory', '', 'link'] "), report
                assert KEY.decode() not in report
            # The second child still runs. It would keep the first link open if it held a copy.
            leases[0].link.close()
            async with asyncio.timeout(2):
                await leases[0]._stopped.wait()
            assert session.live(leases[0]._fence) and other.live(leases[1]._fence)
            leases[1].link.close()
            await leases[1].join()
    return "one socket per child"


async def test_warm_hook() -> str:
    async with Workers(RealClock(), linked=loaded, warm=load) as pool:
        session = device(pool)
        async with session.open():
            lease = await turn_lease(pool, session, 1, loaded)
            assert await lease.link.receive(4) == b"warm"
            await lease.join()
    idle = descriptors()
    waits = []
    for hook in (load_fails, load_exits, load_hangs):
        start = time.monotonic()
        try:
            await process.prewarm(loaded, hook, linked=True)
        except (EOFError, TimeoutError) as error:
            assert KEY.decode() not in repr(error)
        else:
            raise AssertionError("an unavailable child was offered")
        waits.append(time.monotonic() - start)
        assert descriptors() == idle
    assert max(waits[:2]) < 5 <= waits[2] < 5.5
    return f"raise {waits[0]:.2f} s, exit {waits[1]:.2f} s, hang {waits[2]:.2f} s"


async def main() -> None:
    cases: list[Callable[[], Awaitable[str]]] = [
        test_partials_while_streaming,
        test_slow_reader_holds_the_sender,
        test_fenced_children,
        test_child_that_quits,
        test_last_words,
        test_two_slots_inherit_nothing,
        test_warm_hook,
    ]
    with patch.object(process, "create_subprocess_exec", launch_here):
        for case in cases:
            async with asyncio.timeout(120):
                print(case.__name__, "|", await case())


if __name__ == "__main__":
    # The children import this module by name, so the parent must know it by that name too.
    from tests.sv_052 import native_link

    asyncio.run(native_link.main())
