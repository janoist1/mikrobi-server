"""One isolated interpreter per execution. No pickle, shell or inherited environment."""

import sys
from asyncio import (
    CancelledError,
    Event,
    create_subprocess_exec,
    get_running_loop,
    subprocess,
    timeout,
)
from collections.abc import Callable, Coroutine
from typing import Protocol

from mikrobi.runtime_workers.link import Link, LinkedWork, open_link
from mikrobi.sessions.core.ports import Effect


class Child(Protocol):
    """Pre: warmed and idle. Start at most once. Signals never imply exit.

    Post: wait returns the observed exit code. Even a failed dispatch must
    be reaped. Only the owner loop may signal or consume the child.
    A link belongs to this child alone. Reaping frees its descriptor.
    """

    link: Link | None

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
    def __init__(self, process: subprocess.Process, link: Link | None) -> None:
        self.process = process
        self.link = link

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
        status = status or int(not await self._status(b"D"))
        if self.link is not None:
            # Only a verified success leaves last words.
            self.link.close() if status else self.link.finish()
        return status


async def complete(work: Coroutine[object, None, object]) -> None:
    """Run work to its end. A cancelled owner must not cancel the sole waiter on a child."""
    finished = Event()
    running = get_running_loop().create_task(work)
    running.add_done_callback(lambda _: finished.set())
    interrupted = False
    while not finished.is_set():
        try:
            await finished.wait()
        except CancelledError:
            interrupted = True
    running.result()
    if interrupted:
        raise CancelledError


def _entry(module: str, work: Callable[..., object]) -> str:
    name = work.__name__
    if work.__module__ != module or vars(sys.modules[module]).get(name) is not work:
        raise ValueError("expected an importable worker")
    return name


async def prewarm(
    work: Effect | LinkedWork,
    warm: Callable[[], object] | None = None,
    *,
    linked: bool = False,
) -> Child:
    """Resolve the same top-level functions in a fresh interpreter before admission.

    The child runs warm before it reports ready. Linked work gets its own link.
    """
    module = work.__module__
    if module == "__main__":
        raise ValueError("expected an importable worker")
    names = _entry(module, work), _entry(module, warm) if warm else ""
    link, theirs = open_link() if linked else (None, None)
    number = theirs.fileno() if theirs else None
    try:
        process = await create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            "-m",
            "mikrobi.runtime_workers.child",
            module,
            *names,
            "link" if linked else "",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={},
            pass_fds=() if number is None else (number,),
        )
    except BaseException:
        if link:
            link.close()
        raise
    finally:
        if theirs:
            theirs.close()
    child = _Interpreter(process, link)
    try:
        assert process.stdin is not None and process.stdout is not None
        if number is not None:
            process.stdin.write(number.to_bytes(4, "big"))
        async with timeout(5):
            if await process.stdout.readexactly(1) != b"R":
                raise RuntimeError("worker unavailable")
    except BaseException:
        if link:
            link.close()
        child.kill()
        await complete(child.wait())
        raise
    return child
