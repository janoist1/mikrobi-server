"""Carry SIGTERM and SIGINT into the event loop without losing or duplicating one."""

from asyncio import AbstractEventLoop, get_running_loop
from collections import deque
from collections.abc import Callable
from signal import SIGINT, SIGTERM, signal


class StopRelay:
    """Queues stop signals until a service is connected.

    The handler can run between any two bytecodes of the main thread: before the loop exists,
    while it runs and after it closed. So it only appends, and only the loop removes.
    loop.add_signal_handler covers just the middle part.
    """

    def __init__(self, arm_hard_exit: Callable[[float], None], hard_exit_seconds: float) -> None:
        self.hard_exit_seconds = hard_exit_seconds
        self._arm_hard_exit = arm_hard_exit
        self._armed = False
        self._received: deque[int] = deque()
        self._loop: AbstractEventLoop | None = None
        self._deliver: Callable[[], None]

    def install(self) -> None:
        for signum in (SIGTERM, SIGINT):
            signal(signum, self.receive)

    def receive(self, signum: int, _frame: object) -> None:
        # Armed here and not on the loop, which may be blocked. Python runs this handler only
        # between bytecodes. A native call that never returns needs the container's SIGKILL.
        if not self._armed:
            self._armed = True
            self._arm_hard_exit(self.hard_exit_seconds)
        self._received.append(signum)
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._flush)

    def pending(self) -> bool:
        """True from the moment a signal arrives until the loop has delivered it."""
        return bool(self._received)

    def connect(self, deliver: Callable[[], None]) -> None:
        """Call `deliver` on the running loop once per signal, including earlier ones."""
        self._deliver = deliver
        self._loop = get_running_loop()
        self._flush()

    def _flush(self) -> None:
        while self._received:
            self._received.popleft()
            self._deliver()
