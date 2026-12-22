"""One isolated interpreter per execution. No pickle, shell or inherited environment."""

import sys
from asyncio import create_subprocess_exec, subprocess, timeout
from typing import Protocol

from mikrobi.sessions.core.ports import Effect


class Child(Protocol):
    """Pre: warmed and idle. Start at most once. Signals never imply exit.

    Post: wait returns the observed exit code. Even a failed dispatch must
    be reaped. Only the owner loop may signal or consume the child.
    """

    def start(self) -> None:
        """Submit the sole command to a ready interpreter."""
        ...

    async def entered(self) -> bool:
        """Confirm command receipt or report lost status."""
        ...

    def terminate(self) -> None:
        """Request exit without waiting for it."""
        ...

    def kill(self) -> None:
        """Force exit even if termination was ignored."""
        ...

    async def wait(self) -> int:
        """Reap the interpreter. Zero requires a verified completion byte."""
        ...


class _Interpreter:
    def __init__(self, process: subprocess.Process) -> None:
        self.process = process

    def start(self) -> None:
        stream = self.process.stdin
        assert stream is not None
        stream.write(b"G")
        stream.close()

    async def entered(self) -> bool:
        return await self._status(b"S")

    async def _status(self, expected: bytes) -> bool:
        stream = self.process.stdout
        assert stream is not None
        try:
            return await stream.read(1) == expected
        except OSError:
            return False

    def terminate(self) -> None:
        try:
            self.process.terminate()
        except ProcessLookupError:
            pass  # Exit raced the signal. Still require wait.

    def kill(self) -> None:
        try:
            self.process.kill()
        except ProcessLookupError:
            pass

    async def wait(self) -> int:
        status = await self.process.wait()
        # Early clean exit (e.g. SystemExit) is not proof of completion.
        return status or int(not await self._status(b"D"))


async def prewarm(work: Effect) -> Child:
    """Resolve the same top-level function in a fresh interpreter before admission."""
    module = work.__module__
    name = work.__name__
    if module == "__main__" or vars(sys.modules[module]).get(name) is not work:
        raise ValueError("expected an importable worker")
    process = await create_subprocess_exec(
        sys.executable,
        "-I",
        "-B",
        "-m",
        "mikrobi.runtime_workers.child",
        module,
        name,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={},
    )
    child = _Interpreter(process)
    try:
        assert process.stdout is not None
        async with timeout(5):
            if await process.stdout.readexactly(1) != b"R":
                raise RuntimeError("worker unavailable")
    except BaseException:
        child.kill()
        await child.wait()
        raise
    return child
