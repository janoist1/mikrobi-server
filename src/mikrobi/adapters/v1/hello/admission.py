"""Single-loop native upgrade and acknowledgement ownership."""

from asyncio import CancelledError, Event, Task, TaskGroup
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
from mikrobi.sessions.core.ports import Clock, Effect, Frame, Socket, wait_until
from mikrobi.sessions.core.writer import WRITE_US

HELLO_US = 5_000_000
type Finish = Callable[[str, int], None]


class _Phase(Enum):
    HTTP = "http"
    WAITING = "waiting"
    SELECTING = "selecting"
    READY = "ready"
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
    """HTTP -> waiting -> selecting -> ready -> pending -> written -> drained.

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
        self._phase = _Phase.HTTP
        self._deadline = 0
        self._timer: Task[None] | None = None
        self._ack = ""
        self._session: _SessionSocket | None = None

    def upgraded(self) -> bool:
        """Transport callback at irrevocable 101 commitment. Never rearm on replay."""
        if self._phase is not _Phase.HTTP or not self.check():
            return False
        self._phase = _Phase.WAITING
        self._deadline = self._clock.now + HELLO_US
        self._timer = self._group.create_task(self._timeout())
        return True

    def _disarm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    async def _timeout(self, start: Event | None = None) -> None:
        if start is not None:
            await start.wait()
        await wait_until(self._clock, self._deadline)
        self.check()

    def check(self) -> bool:
        if self._phase is _Phase.CLOSED:
            return False
        if not self._access.is_current(self.admission):
            if self._phase is _Phase.HTTP:
                self._release()
            else:
                self._fail(ControlError("policy", 1008))
        elif self._timer is not None and self._clock.now >= self._deadline:
            self._fail(ControlError("overload", 1013) if self._selection else ControlError())
        else:
            return True
        return False

    def receive(self, frame: Frame, *, raw_text: bool = False) -> str | None:
        """Observe a complete frame. A second frame before commit is always fatal."""
        if not self.check() or self._phase is _Phase.HTTP:
            return None
        if self._phase is not _Phase.WAITING:
            self._fail(ControlError())
            return None
        self._disarm()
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
        ack = selection.wire()
        if not self._selecting() or not self.check():
            return None
        self._selection = selection
        self._ack = ack
        self._phase = _Phase.READY
        return ack

    def _selecting(self) -> bool:
        # A synchronous owner callback may have closed this socket.
        return self._phase is _Phase.SELECTING

    def _allowed(self) -> bool:
        return self.check() and self._phase is _Phase.PENDING

    def _committed(self) -> None:
        if self._allowed():
            self._phase = _Phase.WRITTEN

    async def send_ack(self, socket: Socket) -> bool:
        """Write once. Only successful drain transfers the writer to the session."""
        if self._phase is not _Phase.READY or not self.check():
            return False
        self._session = _SessionSocket(self, socket)
        self._phase = _Phase.PENDING
        # Prepare the watchdog first. An eager task must wait for the deadline.
        start = Event()
        self._timer = self._group.create_task(self._timeout(start))
        try:
            start.set()
            self._deadline = self._clock.now + WRITE_US
            await socket.send(self._ack, self._allowed, self._committed)
        except CancelledError:
            self._session.abort(1011)
            raise
        except Exception:
            self._session.abort(1011)
            return False
        if self.opened is None:
            self._session.abort(1011)
            return False
        self._phase = _Phase.DRAINED
        self._disarm()
        self._session.ready.set()
        return True

    @property
    def session_socket(self) -> Socket:
        """The only socket to pass to SV-006, accessible from commit onward."""
        if self.opened is None or self._session is None:
            raise RuntimeError("session is not open")
        return self._session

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
            self._disarm()
            self._access.release(self.admission)
            if self._session:
                self._session.ready.set()


class _SessionSocket:
    """One SV-006 writer. Abort and input never wait behind hello_ack."""

    def __init__(self, owner: Handshake, socket: Socket) -> None:
        self._owner = owner
        self._socket = socket
        self.ready = Event()

    async def receive(self) -> Frame:
        return await self._socket.receive()

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        await self.ready.wait()
        if not self._owner.check() or not allowed():
            raise ConnectionError
        await self._socket.send(frame, allowed, committed)

    def abort(self, code: int) -> None:
        if self._owner._phase is not _Phase.CLOSED:
            self._owner._release()
            self._socket.abort(code)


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
