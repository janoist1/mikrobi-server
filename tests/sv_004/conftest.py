"""Virtual time and process-state isolation for the runtime tests."""

import asyncio
import json
import logging
import os
import selectors
import signal
import sys
import threading
from collections.abc import Callable, Coroutine, Iterator
from typing import Any

import pytest

from mikrobi.runtime import __main__ as entry
from mikrobi.runtime import diagnostics

Events = Callable[[], list[dict[str, Any]]]
RunVirtual = Callable[[Coroutine[Any, Any, Any]], Any]


class JumpingSelector(selectors.SelectSelector):
    """Advances a virtual clock to the next timer instead of waiting for it."""

    now = 0.0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        ready = super().select(0)
        if not ready:
            assert timeout is not None, "nothing left that could wake the loop"
            self.now += timeout
        return ready


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.clock = JumpingSelector()
        super().__init__(self.clock)

    def time(self) -> float:
        return self.clock.now


def run_on_virtual_time(coroutine: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coroutine, loop_factory=VirtualLoop)


@pytest.fixture(scope="session")
def virtual() -> RunVirtual:
    return run_on_virtual_time


@pytest.fixture
def events(capfd: pytest.CaptureFixture[str]) -> Events:
    return lambda: [json.loads(line) for line in capfd.readouterr().out.splitlines()]


@pytest.fixture(autouse=True)
def loop_of_the_others() -> Iterator[None]:
    """asyncio.run() drops the loop that pytest-asyncio keeps for this thread. The garbage collector
    then reports it as unclosed in whatever test runs at that moment, here mostly the one with 200
    examples."""
    policy: Any = asyncio.get_event_loop_policy()
    kept = getattr(policy._local, "_loop", None)
    yield
    if kept is not None:
        asyncio.set_event_loop(kept)


@pytest.fixture(autouse=True)
def process_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """main() changes descriptors, process-wide hooks and signal handlers, and can arm a real process exit."""

    def forbidden(seconds: float, *, file: int, exit: bool) -> None:
        raise AssertionError("a test armed the real hard exit")

    monkeypatch.setattr(entry, "dump_traceback_later", forbidden)
    monkeypatch.setattr(logging.root, "handlers", [])
    for owner, hook in (
        (sys, "excepthook"),
        (sys, "unraisablehook"),
        (threading, "excepthook"),
    ):
        monkeypatch.setattr(owner, hook, getattr(owner, hook))
    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGINT)}
    saved = {descriptor: os.dup(descriptor) for descriptor in (1, 2)}
    yield
    for descriptor, copy in saved.items():
        os.dup2(copy, descriptor)
        os.close(copy)
    if diagnostics._output != diagnostics.STDOUT:
        os.close(diagnostics._output)
        diagnostics._output = diagnostics.STDOUT
    for signum, handler in previous.items():
        signal.signal(signum, handler)
