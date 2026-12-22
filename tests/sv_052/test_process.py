"""The guarded pytest process never launches a child."""

import asyncio
import signal
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from mikrobi.runtime_workers.process import prewarm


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
    from io import BytesIO
    from types import SimpleNamespace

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
