"""The guarded pytest process never launches a child."""

import asyncio
import os
import signal
import socket
import sys
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import suppress
from io import BytesIO
from types import SimpleNamespace
from types import coroutine as coroutine_type
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from mikrobi.runtime_workers.link import Pipe
from mikrobi.runtime_workers.process import prewarm
from tests.sv_052 import native_link


@pytest.mark.asyncio
async def test_process_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = Mock()
    proc.stdout.readexactly = AsyncMock(return_value=b"R")
    proc.stdout.read = AsyncMock(side_effect=[b"S", b"D"])
    proc.wait = AsyncMock(return_value=0)
    launch = AsyncMock(return_value=proc)
    monkeypatch.setattr("mikrobi.runtime_workers.process.create_subprocess_exec", launch)
    child = await prewarm(signal.pause)
    assert launch.await_args
    args, kwargs = launch.await_args
    assert args[:5] == (sys.executable, "-I", "-B", "-m", "mikrobi.runtime_workers.child")
    assert kwargs["env"] == {} and kwargs["stderr"] == asyncio.subprocess.DEVNULL
    assert args[5:] == (signal.pause.__module__, "pause", "", "") and kwargs["pass_fds"] == ()
    proc.stdin.write.assert_not_called()
    child.start()
    proc.stdin.write.assert_called_once_with(b"G")
    assert await child.entered()
    child.terminate()
    proc.terminate.assert_called_once()
    child.kill()
    proc.kill.assert_called_once()
    assert await child.wait() == 0
    proc.wait.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_handshake_reaps(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = Mock()
    proc.stdout.readexactly = AsyncMock(return_value=b"?")
    proc.wait = AsyncMock(return_value=1)
    launch = AsyncMock(return_value=proc)
    monkeypatch.setattr("mikrobi.runtime_workers.process.create_subprocess_exec", launch)
    with pytest.raises(RuntimeError):
        await prewarm(signal.pause)
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()
    with pytest.raises(ValueError):
        await prewarm(lambda: None)
    launch.assert_awaited_once()


@pytest.mark.asyncio
async def test_exit_zero_alone_is_not_success(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = Mock()
    proc.stdout.readexactly = AsyncMock(return_value=b"R")
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.wait = AsyncMock(return_value=0)
    proc.terminate.side_effect = proc.kill.side_effect = ProcessLookupError
    monkeypatch.setattr(
        "mikrobi.runtime_workers.process.create_subprocess_exec", AsyncMock(return_value=proc)
    )
    child = await prewarm(signal.pause)
    child.start()
    assert not await child.entered()
    child.terminate()
    child.kill()
    assert await child.wait() != 0
    proc.wait.assert_awaited_once()


@pytest.mark.parametrize("command", [b"", b"G"])
def test_worker_command(monkeypatch: pytest.MonkeyPatch, command: bytes) -> None:
    from mikrobi.runtime_workers.child import main

    events: list[bytes] = []
    worker = SimpleNamespace(run=lambda: events.append(b"work"))
    stream = SimpleNamespace(buffer=BytesIO(command))
    module = "mikrobi.runtime_workers.child."
    monkeypatch.setattr(
        module + "sys", SimpleNamespace(argv=["", "fixture", "run", "", ""], stdin=stream)
    )
    monkeypatch.setattr(module + "dup", lambda fd: 3)
    monkeypatch.setattr(module + "dup2", lambda source, target: events.append(b"redirect"))
    monkeypatch.setattr(module + "write", lambda fd, data: events.append(data))
    monkeypatch.setattr(module + "close", lambda fd: events.append(b"close"))
    monkeypatch.setattr(module + "import_module", lambda name: worker)
    if command:
        main()
        assert events == [b"redirect", b"R", b"S", b"work", b"D", b"close"]
    else:
        with pytest.raises(SystemExit):
            main()
        assert events == [b"redirect", b"R", b"close"]


@pytest.mark.asyncio
async def test_lost_status_pipe_still_reaps(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = Mock()
    proc.stdout.readexactly = AsyncMock(return_value=b"R")
    proc.stdout.read = AsyncMock(side_effect=BrokenPipeError)
    proc.wait = AsyncMock(return_value=-9)
    monkeypatch.setattr(
        "mikrobi.runtime_workers.process.create_subprocess_exec", AsyncMock(return_value=proc)
    )
    child = await prewarm(signal.pause)
    child.start()
    assert not await child.entered()
    child.terminate()
    child.kill()
    assert await child.wait() == -9
    proc.wait.assert_awaited_once()


def warmed() -> None:
    raise AssertionError("ran in the parent")


def linked(pipe: Pipe) -> None:
    raise AssertionError("ran in the parent")


@pytest.mark.asyncio
async def test_link_reaches_one_child_only_as_a_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = Mock()
    proc.stdout.readexactly = AsyncMock(return_value=b"R")
    proc.stdout.read = AsyncMock(return_value=b"D")
    proc.wait = AsyncMock(return_value=0)
    kept: list[socket.socket] = []

    async def launch(*args: str, **kwargs: Any) -> Mock:
        (number,) = kwargs["pass_fds"]
        assert args[5:] == (__name__, "linked", "warmed", "link") and kwargs["env"] == {}
        kept.append(
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM, fileno=os.dup(number))
        )  # What the new process holds.
        numbers.append(number)
        return proc

    numbers: list[int] = []
    monkeypatch.setattr("mikrobi.runtime_workers.process.create_subprocess_exec", launch)
    idle = len(os.listdir("/dev/fd"))
    child = await prewarm(linked, warmed, linked=True)
    proc.stdin.write.assert_called_once_with(numbers[0].to_bytes(4, "big"))
    assert child.link and len(os.listdir("/dev/fd")) == idle + 2  # The child's end is closed here.
    with kept[0] as end:
        await child.link.send(b"key")
        assert end.recv(9) == b"key"
        end.sendall(b"last")
    assert await child.wait() == 0
    assert len(os.listdir("/dev/fd")) == idle
    assert await child.link.receive(4) == b"last"


@pytest.mark.asyncio
async def test_exit_zero_without_completion_leaves_no_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = Mock()
    proc.stdout.readexactly = AsyncMock(return_value=b"R")
    proc.wait = AsyncMock(return_value=0)
    ends: list[socket.socket] = []

    async def launch(*args: str, **kwargs: Any) -> Mock:
        (number,) = kwargs["pass_fds"]
        ends.append(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM, fileno=os.dup(number)))
        return proc

    async def status(size: int) -> bytes:
        for _ in range(5):  # The verdict comes later than the exit.
            await asyncio.sleep(0)
        assert not receiving.done()
        return b""

    proc.stdout.read = status
    monkeypatch.setattr("mikrobi.runtime_workers.process.create_subprocess_exec", launch)
    child = await prewarm(linked, linked=True)
    assert child.link
    receiving = asyncio.create_task(child.link.receive(4))
    with ends[0] as end:
        end.sendall(b"xy")
        assert await child.wait() != 0
        assert child.link._sock is None  # Or the next line would wait forever.
        assert await receiving == b"" and await child.link.receive(2) == b""


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["launch", "warm"])
async def test_unavailable_child_leaves_no_descriptor(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    proc = Mock()
    proc.stdout.readexactly = AsyncMock(side_effect=asyncio.IncompleteReadError(b"", 1))
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.wait = AsyncMock(return_value=1)
    launch = AsyncMock(return_value=proc, side_effect=OSError if failure == "launch" else None)
    monkeypatch.setattr("mikrobi.runtime_workers.process.create_subprocess_exec", launch)
    idle = len(os.listdir("/dev/fd"))
    with pytest.raises((OSError, EOFError)):
        await prewarm(linked, warmed, linked=True)
    assert len(os.listdir("/dev/fd")) == idle
    assert proc.kill.called is proc.wait.called is (failure == "warm")


@pytest.mark.asyncio
async def test_failed_write_and_second_cancel_still_reap(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = Mock()
    proc.stdout.read = AsyncMock(return_value=b"")
    proc.stdin.write.side_effect = BrokenPipeError
    exited = asyncio.Event()

    async def wait() -> int:
        await exited.wait()
        return -9

    proc.wait = wait
    launch = AsyncMock(return_value=proc)
    monkeypatch.setattr("mikrobi.runtime_workers.process.create_subprocess_exec", launch)
    idle = len(os.listdir("/dev/fd"))
    starting = asyncio.create_task(prewarm(linked, linked=True))
    for _ in range(3):
        await asyncio.sleep(0)
        assert proc.kill.called and len(os.listdir("/dev/fd")) == idle
        starting.cancel()
    await asyncio.sleep(0)
    assert not starting.done()  # Its child has not been reaped yet.
    exited.set()
    with pytest.raises(asyncio.CancelledError):
        await starting


@pytest.mark.asyncio
async def test_plain_launch_failure_and_main_module(monkeypatch: pytest.MonkeyPatch) -> None:
    launch = AsyncMock(side_effect=OSError)
    monkeypatch.setattr("mikrobi.runtime_workers.process.create_subprocess_exec", launch)
    with pytest.raises(OSError):
        await prewarm(signal.pause)

    def local() -> None: ...

    local.__module__ = "__main__"
    with pytest.raises(ValueError, match="importable worker"):
        await prewarm(local)
    launch.assert_awaited_once()


@pytest.mark.asyncio
async def test_hook_must_be_importable_from_the_same_module() -> None:
    for hook in (lambda: None, signal.pause):
        with pytest.raises(ValueError, match="importable worker"):
            await prewarm(linked, hook, linked=True)


@pytest.mark.parametrize("number", [b"", bytes(3)])
def test_short_descriptor_number_is_refused(number: bytes) -> None:
    from mikrobi.runtime_workers.child import adopt

    with pytest.raises(SystemExit):
        adopt(number)


async def coroutine() -> None: ...


@coroutine_type
def awaitable_generator() -> Generator[None]:
    yield


def generator() -> Generator[None]:
    yield


async def async_generator() -> AsyncGenerator[None]:
    yield


# Hooks whose body nobody would run.
BODIES: dict[str, Callable[[], Any]] = {
    "async": coroutine,
    "coroutine": awaitable_generator,
    "generator": generator,
    "async generator": async_generator,
}


@pytest.mark.parametrize("fails", ["", "warm", *BODIES, "work"])
def test_linked_command(monkeypatch: pytest.MonkeyPatch, fails: str) -> None:
    from mikrobi.runtime_workers import child

    ours, theirs = socket.socketpair()
    number = os.dup(theirs.fileno())
    os.set_inheritable(number, True)
    theirs.close()
    events: list[bytes] = []
    body = BODIES[fails]() if fails in BODIES else None
    if body and fails != "async generator":
        body.close()  # Never run, so it would warn.

    def load() -> object:
        events.append(b"warm")
        if fails == "warm":
            raise ImportError
        return body or iter([SimpleNamespace()])  # A plain result, even an iterator, is fine.

    def work(pipe: socket.socket) -> None:
        assert not pipe.get_inheritable()
        pipe.sendall(pipe.recv(4))
        if fails == "work":
            raise ValueError

    stream = SimpleNamespace(buffer=BytesIO(number.to_bytes(4, "big") + b"G"))
    argv = ["", "fixture", "work", "load", "link"]
    monkeypatch.setattr(child, "sys", SimpleNamespace(argv=argv, stdin=stream))
    monkeypatch.setattr(child, "dup", lambda fd: 3)
    monkeypatch.setattr(child, "dup2", lambda source, target: None)
    monkeypatch.setattr(child, "write", lambda fd, data: events.append(data))
    monkeypatch.setattr(child, "close", lambda fd: None)
    monkeypatch.setattr(child, "import_module", lambda name: SimpleNamespace(work=work, load=load))
    ours.sendall(b"echo")
    with ours:
        if fails:
            with pytest.raises((ImportError, TypeError, ValueError)):
                child.main()
        else:
            child.main()
        count = {"": 4, "work": 3}.get(fails, 1)
        assert events == [b"warm", b"R", b"S", b"D"][:count]
        if count > 1:
            assert ours.recv(9) == b"echo"
            assert ours.recv(9) == b""
        else:
            # The child left our bytes unread, which Linux reports as a reset.
            with suppress(ConnectionResetError):
                assert ours.recv(9) == b""


@pytest.mark.asyncio
@pytest.mark.parametrize("breaks", [False, True])
async def test_native_samples_are_printed_before_they_are_judged(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], breaks: bool
) -> None:
    async def ends_with(work: object, first: int, took: list[int]) -> None:
        took += [1_000] * 109
        if breaks:
            raise ConnectionError
        took.append(100_001)

    monkeypatch.setattr(native_link, "ends_with", ends_with)
    with pytest.raises(ConnectionError if breaks else AssertionError):
        await native_link.test_fenced_children()
    valid, over, worst = (109, 0, 1_000) if breaks else (110, 1, 100_001)
    assert capsys.readouterr().out == (
        f"silent abort | valid={valid}/110 over 100000 us={over}"
        f" p50=1000.0 p95=1000 p99=1000 max={worst} us\n"
    )


def test_native_cohort_must_be_complete(capsys: pytest.CaptureFixture[str]) -> None:
    with native_link.measured("late", 20_000, 2) as took:
        took += [5, 20_000]
    samples: list[int]
    for samples in ([], [5]):
        with (
            pytest.raises(AssertionError),
            native_link.measured("late", 20_000, 2) as took,
        ):
            took += samples
    printed = capsys.readouterr().out.splitlines()
    assert [line.split(" p50")[0] for line in printed] == [
        f"late | valid={count}/2 over 20000 us=0" for count in (2, 0, 1)
    ]
