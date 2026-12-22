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
from mikrobi.providers.gateway.resolver import Resolver as GatewayResolver
from mikrobi.providers.tts.resolver import Resolver as SpeechResolver
from tests.sv_054.bench import Job, Loop

type Stack = tuple[tuple[object, int], ...]
RESOLVERS = {GatewayResolver._lookup.__code__, SpeechResolver._lookup.__code__}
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


def suspended(task: asyncio.Task[Any]) -> Stack:
    """Where the task and every coroutine that it awaits are suspended."""
    found, inner = [], task.get_coro()
    while inner is not None:
        kind = next((k for k in ("cr", "ag", "gi") if hasattr(inner, f"{k}_code")), None)
        if kind is None:
            break
        frame = getattr(inner, f"{kind}_frame")
        found.append((getattr(inner, f"{kind}_code"), frame.f_lasti if frame else -1))
        inner = getattr(inner, "gi_yieldfrom" if kind == "gi" else f"{kind}_await")
    return tuple(found)


class Counting:
    """Pre: made on the loop before the turn starts. `children` lists the ones of the pool,
    `endpoints` the hosts that the shared resolvers of the service are configured for."""

    def __init__(
        self,
        loop: Loop,
        patch: pytest.MonkeyPatch,
        children: list[Any],
        endpoints: frozenset[str],
    ) -> None:
        self._loop, self._children, self._endpoints = loop, children, endpoints
        self._tasks = {task: suspended(task) for task in asyncio.all_tasks()}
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
        shared = [job for job in jobs if self._shared(job)]
        lookups = Counter(job.host for job in shared)
        # The result still has to go back from the thread to the resolver. That is one lookup.
        resolved = [job for job in self._loop.jobs if self._shared(job)]
        resolving = {job.owner for job in resolved}
        # The current task is the one that measures.
        tasks = asyncio.all_tasks() - set(declared) - resolving - {asyncio.current_task()}
        work = (
            # A task from before the turn is idle only where it was suspended then.
            sum(suspended(task) != self._tasks.get(task) for task in tasks)
            + len(jobs)
            - len(shared)
            # One lookup per endpoint is shared service work. A second one is not.
            + sum(count - 1 for count in lookups.values())
            + self._busy_threads({job.thread for job in resolved})
            + sum(child.running for child in self._children)
            + sum(map(alive, self._pids))
        )
        return Census(work, len(lookups))

    def _shared(self, job: Job) -> bool:
        """The lookup of a configured endpoint, asked for by a resolver of the service."""
        code = getattr(job.owner and job.owner.get_coro(), "cr_code", None)
        return code in RESOLVERS and job.host in self._endpoints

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
