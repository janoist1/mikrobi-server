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
    Limits,
    Reason,
)
from mikrobi.identity.quotas import Quota
from mikrobi.sessions.core.ports import Clock, Effect, Frame, Socket, wait_until
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.core.writer import WRITE_US, Writer

HELLO_US = 5_000_000
NO_SLOTS = Limits(0, 0, Quota(0), 0, 1)
type Finish = Callable[[str, int], None]
type Attempt = Callable[[AccessControl], Admission | Denial]


class _Phase(Enum):
    HTTP = "http"
    ADMITTED = "admitted"
    WAITING = "waiting"
    SELECTING = "selecting"
    READY = "ready"
    PENDING = "pending"
    WRITTEN = "written"
    DRAINED = "drained"
    CLOSED = "closed"


def _attempt(
    listener: DeviceListener, method: str, target: str, headers: Headers, secure: bool
) -> Attempt:
    if secure is not True or not isinstance(listener, DeviceListener):
        return lambda _: Denial(Reason.ROUTE)
    fields = tuple(headers)
    if any(key.lower() == "sec-websocket-extensions" and value.strip() for key, value in fields):
        # No compatible upgrade. Let ADM-1 still decide route and query first.
        fields = tuple((k, v) for k, v in fields if k.lower() != "upgrade")
    return lambda access: access.admit(listener, method, target, fields)


def _refused(access: AccessControl, attempt: Attempt) -> Denial | None:
    """Answer a hopeless request before anything is prepared for it. Holds and fences nothing.

    An access control without slots runs ADM-1 to ADM-5 on the same records and stops at its own
    capacity. The real capacity depends on the socket to replace, so only the 101 decides it.
    """
    result = attempt(AccessControl(access._directory, NO_SLOTS))
    return result if isinstance(result, Denial) and result.reason is not Reason.CAPACITY else None


class Handshake:
    """HTTP -> admitted -> waiting -> selecting -> ready -> pending -> written -> drained.

    Before the 101 there is nothing to lose: no slot, quota, timer or fenced session.
    Only allowed + committed in the same socket step can publish the selection.
    Check at every boundary even if the timer task has not run yet.
    Inv: whatever ends the ack watchdog before the drain also ends the ack write.
    """

    subprotocol = SUBPROTOCOL
    admission: Admission  # Exists from the 101 on.

    def __init__(
        self,
        access: AccessControl,
        attempt: Attempt,
        clock: Clock,
        group: TaskGroup,
        server: Server,
        new_sid: Callable[[], str],
        utc_ms: Callable[[], int],
        finish: Finish,
        lookup: Lookup | None,
    ) -> None:
        self._access = access
        self._attempt: Attempt | None = attempt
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
        self._writing: Task[None] | None = None
        self._ack = ""
        self._socket: _SessionSocket | None = None
        self._session: Session | None = None

    def upgrade(self, write_101: Callable[[], None]) -> Denial | None:
        """Admit, write the 101 and start the hello window in one loop step, once.

        Pre: the transport is open and the 101 is fully prepared, so write_101 only hands it over.
        Post: None after the 101, or the denial to answer instead, with write_101 not called and
        every live session untouched. A raising write_101 charges nothing. Leave the context then.
        """
        attempt, self._attempt = self._attempt, None
        if attempt is None:
            raise RuntimeError("the upgrade was already decided")
        result = attempt(self._access)
        if isinstance(result, Denial):
            self._release()
            return result
        self.admission = result
        self._phase = _Phase.ADMITTED
        write_101()
        self._deadline = self._clock.now + HELLO_US
        self._phase = _Phase.WAITING
        self._access.commit(result)
        self._timer = self._group.create_task(self._timeout())
        return None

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
        if self._phase in (_Phase.HTTP, _Phase.ADMITTED):
            return True
        if not self._access.is_current(self.admission):
            self._fail(ControlError("policy", 1008))
        elif self._timer is not None and self._clock.now >= self._deadline:
            self._fail(ControlError("overload", 1013) if self._selection else ControlError())
        else:
            return True
        return False

    def receive(self, frame: Frame, *, raw_text: bool = False) -> str | None:
        """Observe a complete frame. A second frame before commit is always fatal."""
        if not self.check() or self._phase in (_Phase.HTTP, _Phase.ADMITTED):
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
        # The transport already checked _allowed and took the frame. Expiry
        # here is a drain failure in the open session (SES-1, ERR-1).
        if self._phase is _Phase.PENDING:
            self._phase = _Phase.WRITTEN
            self.check()

    async def send_ack(self, socket: Socket) -> bool:
        """Write once. Only successful drain transfers the writer to the session."""
        if self._phase is not _Phase.READY or not self.check():
            return False
        self._socket = link = _SessionSocket(self, socket)
        self._phase = _Phase.PENDING
        # A child of the handshake, so its context joins the write wherever the caller runs.
        self._writing = self._group.create_task(self._write_ack(link, socket))
        try:
            await link.ready.wait()
        except CancelledError:
            link.abort(1011)
            raise
        return self.opened is not None

    async def _write_ack(self, link: "_SessionSocket", socket: Socket) -> None:
        # Prepare the watchdog first. An eager task must wait for the deadline.
        start = Event()
        self._timer = self._group.create_task(self._timeout(start))
        try:
            start.set()
            self._deadline = self._clock.now + WRITE_US
            await socket.send(self._ack, self._allowed, self._committed)
        except (Exception, CancelledError):
            link.abort(1011)
            return
        if self.opened is None:
            link.abort(1011)
            return
        self._phase = _Phase.DRAINED
        self._disarm()
        link.ready.set()

    @property
    def session(self) -> Session:
        """One session per committed socket, with the original scope and clock."""
        profile = self.opened
        if profile is None or self._socket is None:
            raise RuntimeError("session is not open")
        if self._session is None:
            self._session = _NativeSession(
                self._socket, self._clock, self.admission, self._access, profile
            )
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
            # Mark closed first so Session.close cannot abort the transport
            # recursively or preempt the owner's fatal error and close code.
            admitted = self._phase is not _Phase.HTTP
            self._phase = _Phase.CLOSED
            self._attempt = None
            self._disarm()
            if self._writing is not None:
                self._writing.cancel()
            if self._session is not None:
                self._session.close()
            if admitted:
                self._access.release(self.admission)
            if self._socket:
                self._socket.ready.set()

    def _leave(self) -> None:
        """An unfinished write must not outlive the context that bounds it."""
        if self._socket is not None:
            self._socket.abort(1011)
        self._release()


class _SessionSocket:
    """One SV-006 writer. Abort and input never wait behind hello_ack.

    ready is set once the ack has drained or the handshake is closed.
    """

    def __init__(self, owner: Handshake, socket: Socket) -> None:
        self._owner = owner
        self._socket = socket
        self.ready = Event()

    async def receive(self) -> Frame:
        return await self._socket.receive()

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        if not self._owner.check() or not allowed():
            raise ConnectionError
        await self._socket.send(frame, allowed, committed)

    def abort(self, code: int) -> None:
        if self._owner._phase is not _Phase.CLOSED:
            self._owner._release()
            self._socket.abort(code)


class _OpeningWriter(Writer):
    """Keep the original queue purgeable until the hello writer hands it over."""

    handoff: Event

    async def run(self, group: TaskGroup) -> None:
        await self.handoff.wait()
        await super().run(group)


class _NativeSession(Session):
    """Delay only the output pump. The owner's FEN-7 timer runs independently."""

    def __init__(
        self,
        socket: _SessionSocket,
        clock: Clock,
        admission: Admission,
        access: AccessControl,
        profile: Selection,
    ) -> None:
        super().__init__(
            socket, clock, admission, access.is_current, profile.down, profile.max_payload
        )
        if not socket.ready.is_set():
            # Core interface 3 constructs its writer eagerly. Replace it only
            # before open(), while it owns neither queued work nor a pump.
            writer = _OpeningWriter(
                socket,
                clock,
                profile.down,
                profile.max_payload,
                self.check,
                self.close,
                self._committed,
            )
            writer.handoff = socket.ready
            self._writer = writer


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
    attempt = _attempt(listener, method, target, headers, secure)
    del headers, target
    if refused := _refused(access, attempt):
        yield refused
        return
    failure: Exception | CancelledError | None = None
    async with TaskGroup() as group:
        peer = Handshake(access, attempt, clock, group, server, new_sid, utc_ms, finish, lookup)
        del attempt  # It holds the credential, which the handshake drops at the 101.
        try:
            yield peer
        except (Exception, CancelledError) as error:
            # Join both tasks without wrapping transport loss in an ExceptionGroup.
            failure = error
        finally:
            peer._leave()
    if failure is not None:
        raise failure
