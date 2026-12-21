"""Run loop: owns the lifecycle, the admitted work and the bounded drain."""

from asyncio import CancelledError, Event, Task, TaskGroup, get_running_loop
from collections.abc import Callable, Coroutine
from typing import Any

from mikrobi.runtime.config import RuntimeConfig
from mikrobi.runtime.diagnostics import report
from mikrobi.runtime.health import listening
from mikrobi.runtime.lifecycle import Lifecycle, State

EXIT_CLEAN = 0
EXIT_FAILED = 1  # The service itself failed, or the hard exit in __main__ ended the process.
EXIT_CONFIG = 2
EXIT_CUT_SHORT = 3

Work = Callable[[], Coroutine[Any, Any, None]]


class AdmissionClosed(RuntimeError):
    pass


class Service:
    """Runs admitted work until a stop request, then drains it.

    Invariants: work is admitted only in READY and never while a stop signal is pending.
    A drain cancels admitted work at most once, so its cleanup is not interrupted again.
    A failing item never stops its siblings and does not change the exit status.
    All methods run on the event loop thread.
    """

    _group: TaskGroup

    def __init__(
        self, config: RuntimeConfig, stop_pending: Callable[[], bool] = lambda: False
    ) -> None:
        """`stop_pending` reports a signal that the loop has not delivered yet."""
        self._config = config
        self._stop_pending = stop_pending
        self._lifecycle = Lifecycle(lambda state: report("state", state=state))
        self._tasks: set[Task[None]] = set()
        self._stopping = Event()
        self._cut_short = False

    @property
    def ready(self) -> bool:
        return self._lifecycle.state is State.READY and not self._stop_pending()

    def admit(self, work: Work) -> None:
        """Start `work` in the task group. Raises AdmissionClosed outside READY."""
        if not self.ready:
            raise AdmissionClosed(self._lifecycle.state)
        task = self._group.create_task(self._contain(work))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def request_stop(self) -> None:
        """First call: close admission and start the drain deadline. Next call: cancel now."""
        if self._lifecycle.state is State.STOPPED:
            return
        if self._lifecycle.state is State.DRAINING:
            self._cancel_leftovers()
            return
        self._lifecycle.advance(State.DRAINING)
        self._stopping.set()
        get_running_loop().call_later(self._config.drain_seconds, self._cancel_leftovers)

    async def run(self) -> int:
        """Return the exit status once every admitted task and the listener are gone.

        Requires a fresh service. A stop request may already have arrived. The wait for work
        that ignores its cancellation is unbounded here and ends with the hard exit.
        """
        try:
            async with listening(self._config.health_port, lambda: self.ready):
                await self._serve()
        except Exception as error:
            report("failed", error=type(error).__name__)
            return EXIT_FAILED
        finally:
            self._close_admission()
            self._lifecycle.advance(State.STOPPED)
        return EXIT_CUT_SHORT if self._cut_short else EXIT_CLEAN

    async def _serve(self) -> None:
        async with TaskGroup() as self._group:
            if not self._stopping.is_set() and not self._stop_pending():
                self._lifecycle.advance(State.READY)
            try:
                await self._stopping.wait()
            finally:
                # When run() is cancelled, the group cancels the work next.
                self._close_admission()
            # Leaving the group waits for the admitted work.

    def _close_admission(self) -> None:
        if self._lifecycle.state is not State.DRAINING:
            self._lifecycle.advance(State.DRAINING)

    async def _contain(self, work: Work) -> None:
        try:
            await work()
        except CancelledError:
            raise
        except BaseException as error:
            # Includes SystemExit, which asyncio would raise out of the loop with its text.
            report("work_failed", error=type(error).__name__)

    def _cancel_leftovers(self) -> None:
        if self._cut_short:
            return
        # A finished task stays in the set until its callback runs, and cancel() returns False.
        cancelled = [task for task in self._tasks if task.cancel()]
        if cancelled:
            self._cut_short = True
            report("drain_cut_short", tasks=len(cancelled))
