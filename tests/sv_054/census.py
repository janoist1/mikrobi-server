"""What still works for a turn beside its session: tasks, jobs, busy threads and children."""

import asyncio
import os
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Iterable
from concurrent.futures.thread import _worker
from types import FrameType
from typing import Any, Protocol

import pytest

from mikrobi.providers.cancel.qualify import Census
from tests.sv_054.bench import Loop

type Stack = tuple[tuple[object, int], ...]
POOL_CHILD = "mikrobi.runtime_workers.child"


class Running(Protocol):
    @property
    def running(self) -> bool: ...


def stack(frame: FrameType | None) -> Stack:
    found = []
    while frame is not None:
        found.append((frame.f_code, frame.f_lasti))
        frame = frame.f_back
    return tuple(found)


class Counting:
    """Pre: made on the loop before the turn starts. `children` lists the ones of the pool."""

    def __init__(self, loop: Loop, patch: pytest.MonkeyPatch, children: list[Any]) -> None:
        self._loop, self._children = loop, children
        self._tasks = asyncio.all_tasks()
        frames = sys._current_frames()
        self._parked = {ident: stack(frame) for ident, frame in frames.items()}
        self._pids: list[int] = []
        execute = subprocess.Popen._execute_child  # type: ignore[attr-defined]

        def recorded(process: Any, *args: Any, **kwargs: Any) -> None:
            execute(process, *args, **kwargs)
            if POOL_CHILD not in process.args:
                self._pids.append(process.pid)

        patch.setattr(subprocess.Popen, "_execute_child", recorded)

    def take(self, declared: Iterable[asyncio.Task[Any]]) -> Census:
        """`declared` tasks have an owner that joins or bounds them."""
        jobs = [job for job in self._loop.jobs if not job.done.is_set()]
        lookups = Counter(job.host for job in jobs if job.host is not None)
        tasks = asyncio.all_tasks() - self._tasks - set(declared)
        work = (
            sum(not self._resolves(task) for task in tasks)
            + sum(job.host is None for job in jobs)
            # One lookup per endpoint is shared service work. A second one is not.
            + sum(count - 1 for count in lookups.values())
            + self._busy_threads({job.thread for job in jobs if job.host is not None})
            + sum(child.running for child in self._children)
            + sum(map(alive, self._pids))
        )
        return Census(work, len(lookups))

    @staticmethod
    def _resolves(task: asyncio.Task[Any]) -> bool:
        return getattr(task.get_coro(), "__qualname__", "") == "Resolver._lookup"

    def _busy_threads(self, resolving: set[int | None]) -> int:
        """A thread is idle if it waits for the next job, or exactly where it did before."""
        frames = sys._current_frames()
        busy = 0
        for thread in threading.enumerate():
            ident = thread.ident
            if ident in resolving or ident == threading.get_ident() or ident not in frames:
                continue
            if thread.name.startswith("asyncio-waitpid"):
                continue  # It waits for a child, which is counted itself.
            now = stack(frames[ident])
            busy += now[0][0] is not _worker.__code__ and now != self._parked.get(ident)
        return busy


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
