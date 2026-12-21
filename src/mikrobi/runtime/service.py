"""Run loop: owns the lifecycle, the admitted work and the bounded drain."""

from asyncio import CancelledError, Event, Task, get_running_loop
from collections.abc import Callable, Coroutine
from typing import Any

from mikrobi.runtime.config import RuntimeConfig
from mikrobi.runtime.diagnostics import error_name, report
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

    Invariants: work is admitted only in READY and never while a stop signal is pending. Only
    _cancel_work cancels admitted work, and at most once, so its cleanup is not interrupted.
    A failing item never stops its siblings and does not change the exit status.
    All methods run on the event loop thread.
    """

    def __init__(
        self, config: RuntimeConfig, stop_pending: Callable[[], bool] = lambda: False
    ) -> None:
        """`stop_pending` reports a signal that the loop has not delivered yet."""
        self._config = config
        self._stop_pending = stop_pending
        self._lifecycle = Lifecycle(lambda state: report("state", state=state))
        self._tasks: set[Task[None]] = set()
        self._drained = Event()
        self._cut_short = False

    @property
    def ready(self) -> bool:
        return self._lifecycle.state is State.READY and not self._stop_pending()

    def admit(self, work: Work) -> None:
        """Start `work`. Raises AdmissionClosed outside READY.

        `work` must not raise SystemExit or KeyboardInterrupt in a task that it creates.
        asyncio raises both out of the event loop, which ends the process with status 1.
        """
        # A signal received before this check refuses the work. A later one drains it.
        if not self.ready:
            raise AdmissionClosed(self._lifecycle.state)
        task = get_running_loop().create_task(self._contain(work))
        self._tasks.add(task)
        task.add_done_callback(self._forget)

    def request_stop(self, received: float | None = None) -> None:
        """First call: close admission and start the drain deadline. Next call: cancel now.

        The deadline counts from `received`, the loop time at which the signal arrived.
        """
        if self._lifecycle.state is State.STOPPED:
            return
        if self._lifecycle.state is State.DRAINING:
            self._cancel_work()
            return
        self._close_admission()
        loop = get_running_loop()
        deadline = (loop.time() if received is None else received) + self._config.drain_seconds
        if deadline <= loop.time():
            self._cancel_work()  # A timer would let work that is due now finish first.
        else:
            loop.call_at(deadline, self._cancel_work)

    async def run(self) -> int:
        """Return the exit status once every admitted task and the listener are gone.

        Requires a fresh service. A stop request may already have arrived. The wait for work
        that ignores its cancellation is unbounded here and ends with the hard exit.
        """
        try:
            async with listening(self._config.health_port, lambda: self.ready):
                await self._serve()
        except Exception as error:
            report("failed", error=error_name(type(error)))
            return EXIT_FAILED
        finally:
            self._close_admission()
            self._lifecycle.advance(State.STOPPED)
        return EXIT_CUT_SHORT if self._cut_short else EXIT_CLEAN

    async def _serve(self) -> None:
        """Wait for the drain. Cancelling run() cancels the work, waits for it and re-raises."""
        if self._lifecycle.state is State.STARTING and not self._stop_pending():
            self._lifecycle.advance(State.READY)
        cancelled: CancelledError | None = None
        while not self._drained.is_set():
            try:
                await self._drained.wait()
            except CancelledError as error:
                cancelled = error
                self._close_admission()
                self._cancel_work()
        if cancelled:
            raise cancelled

    def _close_admission(self) -> None:
        if self._lifecycle.state is not State.DRAINING:
            self._lifecycle.advance(State.DRAINING)
        if not self._tasks:
            self._drained.set()

    def _forget(self, task: Task[None]) -> None:
        self._tasks.discard(task)
        if self._lifecycle.state is State.DRAINING and not self._tasks:
            self._drained.set()

    async def _contain(self, work: Work) -> None:
        try:
            await work()
        except CancelledError:
            raise
        except BaseException as error:
            # Includes SystemExit, which asyncio would raise out of the loop with its text.
            report("work_failed", error=error_name(type(error)))

    def _cancel_work(self) -> None:
        if self._cut_short:
            return
        # A finished task stays in the set until its callback runs, and cancel() returns False.
        cancelled = [task for task in self._tasks if task.cancel()]
        if cancelled:
            self._cut_short = True
            report("drain_cut_short", tasks=len(cancelled))
