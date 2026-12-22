"""Single-loop native upgrade and acknowledgement ownership."""

from asyncio import CancelledError, TaskGroup
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from enum import Enum
from json import dumps

from mikrobi.adapters.v1.control import ControlError
from mikrobi.adapters.v1.hello.negotiation import Lookup, Selection, Server, negotiate
from mikrobi.identity.admission import (
    SUBPROTOCOL,
    AccessControl,
    Admission,
    Denial,
    DeviceListener,
    Headers,
    Reason,
)
from mikrobi.sessions.core.ports import Clock, Frame, wait_until
from mikrobi.sessions.core.writer import WRITE_US

HELLO_US = 5_000_000
type Finish = Callable[[str, int], None]


class _Phase(Enum):
    WAITING = "waiting"
    SELECTING = "selecting"
    PENDING = "pending"
    WRITTEN = "written"
    DRAINED = "drained"
    CLOSED = "closed"


def _admit(
    access: AccessControl,
    listener: DeviceListener,
    method: str,
    target: str,
    headers: Headers,
    secure: bool,
) -> Admission | Denial:
    if secure is not True or not isinstance(listener, DeviceListener):
        return Denial(Reason.ROUTE)
    fields = tuple(headers)
    if any(key.lower() == "sec-websocket-extensions" and value.strip() for key, value in fields):
        # No compatible upgrade. Let ADM-1 still decide route and query first.
        fields = tuple((k, v) for k, v in fields if k.lower() != "upgrade")
    return access.admit(listener, method, target, fields)


class Handshake:
    """One successful 101. Waiting -> pending write -> open, or terminal at any step.

    Only allowed + committed in the same socket step can publish the selection.
    Check at every boundary even if the timer task has not run yet.
    """

    subprotocol = SUBPROTOCOL

    def __init__(
        self,
        access: AccessControl,
        admission: Admission,
        clock: Clock,
        group: TaskGroup,
        server: Server,
        new_sid: Callable[[], str],
        utc_ms: Callable[[], int],
        finish: Finish,
        lookup: Lookup | None,
    ) -> None:
        self.admission = admission
        self._access = access
        self._clock = clock
        self._group = group
        self._server = server
        self._new_sid = new_sid
        self._utc_ms = utc_ms
        self._finish = finish
        self._lookup = lookup
        self._selection: Selection | None = None
        self._phase = _Phase.WAITING
        self._deadline = clock.now + HELLO_US
        self._timer = group.create_task(self._timeout(self._deadline))

    async def _timeout(self, deadline: int) -> None:
        await wait_until(self._clock, deadline)
        self.check()

    def check(self) -> bool:
        if self._phase is _Phase.CLOSED:
            return False
        if not self._access.is_current(self.admission):
            self._fail(ControlError("policy", 1008))
        elif self._phase is not _Phase.DRAINED and self._clock.now >= self._deadline:
            self._fail(ControlError("overload", 1013) if self._selection else ControlError())
        else:
            return True
        return False

    def receive(self, frame: Frame, *, raw_text: bool = False) -> str | None:
        """Observe a complete frame. A second frame before commit is always fatal."""
        if not self.check():
            return None
        if self._phase is not _Phase.WAITING:
            self._fail(ControlError())
            return None
        self._phase = _Phase.SELECTING
        try:
            selection = negotiate(
                self.admission.principal,
                frame,
                self._server,
                self._new_sid,
                self._utc_ms,
                self._lookup,
                raw_text=raw_text,
            )
        except ControlError as error:
            self._fail(error)
            return None
        if not self._selecting():
            return None
        self._selection = selection
        # The hello window ends on receipt. Now the ordinary write window starts.
        self._phase = _Phase.PENDING
        self._timer.cancel()
        self._deadline = self._clock.now + WRITE_US
        self._timer = self._group.create_task(self._timeout(self._deadline))
        return self._selection.wire() if self.allowed() else None

    def _selecting(self) -> bool:
        # A synchronous owner callback may have closed this socket.
        return self._phase is _Phase.SELECTING

    def allowed(self) -> bool:
        return self.check() and self._phase is _Phase.PENDING

    def committed(self) -> None:
        if self.allowed():
            self._phase = _Phase.WRITTEN

    def drained(self) -> bool:
        """Successful socket return. Late completion cannot revive the connection."""
        if not self.check() or self._phase is not _Phase.WRITTEN:
            return False
        self._phase = _Phase.DRAINED
        self._timer.cancel()
        return True

    @property
    def opened(self) -> Selection | None:
        if self.check() and self._phase in (_Phase.WRITTEN, _Phase.DRAINED):
            return self._selection
        return None

    def _fail(self, error: ControlError) -> None:
        if self._phase is _Phase.CLOSED:
            return
        message: dict[str, object] = dict(type="error", v=1, code=error.code, fatal=True)
        if self._phase in (_Phase.WRITTEN, _Phase.DRAINED) and self._selection:
            message["sid"] = self._selection.sid
        self._release()
        self._finish(dumps(message, separators=(",", ":")), error.close)

    def _release(self) -> None:
        if self._phase is not _Phase.CLOSED:
            self._phase = _Phase.CLOSED
            self._timer.cancel()
            self._access.release(self.admission)


@asynccontextmanager
async def native(
    access: AccessControl,
    listener: DeviceListener,
    method: str,
    target: str,
    headers: Headers,
    *,
    secure: bool,
    clock: Clock,
    server: Server,
    new_sid: Callable[[], str],
    utc_ms: Callable[[], int],
    finish: Finish,
    lookup: Lookup | None = None,
) -> AsyncIterator[Handshake | Denial]:
    """Enter at the upgrade decision. See the package contract for transport duties."""
    result = _admit(access, listener, method, target, headers, secure)
    del headers, target
    if isinstance(result, Denial):
        yield result
        return
    if not access.commit(result):
        access.release(result)
        yield Denial(Reason.CREDENTIAL)
        return
    failure: Exception | CancelledError | None = None
    async with TaskGroup() as group:
        peer = Handshake(access, result, clock, group, server, new_sid, utc_ms, finish, lookup)
        try:
            yield peer
        except (Exception, CancelledError) as error:
            # Join the watchdog without wrapping transport loss in an ExceptionGroup.
            failure = error
        finally:
            peer._release()
    if failure is not None:
        raise failure
