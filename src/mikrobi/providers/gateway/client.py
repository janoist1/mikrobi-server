"""One service-owned pool. See the package contract."""

from asyncio import CancelledError, Event, TaskGroup, sleep
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from json import dumps
from typing import Protocol

from aiohttp import (
    ClientHandlerType,
    ClientRequest,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    DummyCookieJar,
    TCPConnector,
)
from aiohttp.abc import AbstractStreamWriter
from aiohttp.connector import Connection

from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.identity.quotas import Reservation
from mikrobi.providers.gateway.resolver import ADDONS, Resolver
from mikrobi.providers.gateway.stream import (
    ATTEMPT_UNITS,
    MAX_TOKENS,
    TALE_TOKENS,
    TALE_UNITS,
    Events,
    Reply,
    ToolCall,
)
from mikrobi.sessions.core.ports import Clock, Fence, wait_until
from mikrobi.sessions.core.session import CancelHook, Session

TOTAL_US = 20_000_000
TALE_US = 60_000_000  # It is spoken while the model still writes.
POOL_SIZE = 2
# Refused before the model did anything, so nobody pays. A 5xx may come from a model that worked.
UNPAID = frozenset({400, 401, 403, 404, 429})
LIMITS = ClientTimeout(total=TOTAL_US / 1e6, connect=5, sock_read=10)
TALE_LIMITS = ClientTimeout(total=TALE_US / 1e6, connect=5, sock_read=10)
# Book a conservative byte allowance plus template overhead and completion tokens.
REQUEST_BYTES = ATTEMPT_UNITS - MAX_TOKENS - 1024
type Sink = Callable[[Fence, str], bool]
type Functions = tuple[dict[str, object], ...]
type Answered = Callable[[bool], None]
"""Once per attempt: a complete answer, or a failure of the service. Nothing after a cancel."""
type Slot = tuple[str, str]  # Household and device.


def _addon(host: str) -> bool:
    """The repository and the slug, such as local-gateway. It has a hyphen and no dot, so it is
    neither an address nor a name of the home network."""
    parts = host.split("-")
    return len(parts) > 1 and all(part.isascii() and part.isalnum() for part in parts)


def _allowed(endpoint: str, loopback_http: bool, container_http: bool) -> bool:
    """HTTPS to anyone. Plain HTTP only on request: to the literal 127.0.0.1, because a name can
    resolve to another machine, or to the name of an add-on, whose address the resolver checks."""
    scheme, _, rest = endpoint.partition("://")
    host = authority = rest.split("/")[0]
    if ":" in authority and not authority.endswith("]"):
        host, _, port = authority.rpartition(":")
        digits = port.isascii() and port.isdigit() and len(port) < 6
        if not digits or not 0 < int(port) < 65_536 or (":" in host and host[-1:] != "]"):
            return False
    if scheme == "https":
        return bool(host)
    if scheme != "http":
        return False
    if container_http is True and _addon(host):
        return True
    return loopback_http is True and host == "127.0.0.1"


class Account(Protocol):
    """The part of SV-005 AccessControl that pays for an attempt."""

    def is_current(self, admission: Admission) -> bool:
        """False once the admission is void."""
        ...

    def reserve_usage(self, admission: Admission, units: int) -> Reservation | None:
        """Book the units before the request. None refuses it."""
        ...

    def settle_usage(self, reservation: Reservation, used: int) -> bool:
        """Charge the use. It is the whole reservation if the gateway reported none."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class Config:
    endpoint: str
    model: str
    key: str
    loopback_http: bool = False
    container_http: bool = False
    """Inside the Supervisor only. Plain HTTP then never leaves the network of its containers."""

    @property
    def plain(self) -> bool:
        return self.endpoint.startswith("http://")

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not str
                or not value
                or len(value) > 2048
                or not value.isascii()
                or not value.isprintable()
                or " " in value
                for value in (self.endpoint, self.model, self.key)
            )
            or not _allowed(self.endpoint, self.loopback_http, self.container_http)
            or "@" in self.endpoint
            or "#" in self.endpoint
        ):
            raise ValueError("invalid gateway configuration")


class GatewayError(Exception):
    """Fixed diagnostic only. Never chain a transport or decoding error."""


def _serialize(value: object) -> str:
    return dumps(value, ensure_ascii=False, allow_nan=False)


@asynccontextmanager
async def open_gateway(
    config: Config, access: Account, clock: Clock, answered: Answered = lambda _: None
) -> AsyncIterator["Gateway"]:
    async with TaskGroup() as jobs:
        # A name over plain HTTP is one of an add-on. 127.0.0.1 is never looked up.
        resolver = Resolver(jobs, within=ADDONS if config.plain else "")
        try:
            async with ClientSession(
                connector=TCPConnector(
                    limit=POOL_SIZE,
                    resolver=resolver,
                    use_dns_cache=False,
                    # Racing addresses would make a cancelled turn join the losers.
                    happy_eyeballs_delay=None,
                ),
                request_class=_Request,
                response_class=_Response,
                timeout=LIMITS,
                cookie_jar=DummyCookieJar(),
                json_serialize=_serialize,
                auto_decompress=False,
                trust_env=False,
            ) as pool:
                yield Gateway(config, access, clock, pool, jobs, answered)
        finally:
            resolver.stop()


def _request(
    model: str, prompt: Prompt, functions: Functions
) -> tuple[dict[str, object], set[str]]:
    if (
        len(functions) > 32
        or len(prompt.text) + len(prompt.context) + len(prompt.note) > REQUEST_BYTES
        or not prompt.text.strip()
    ):
        raise ValueError
    body: dict[str, object] = {
        "model": model,
        "messages": prompt.messages(),
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": TALE_TOKENS if prompt.tale else MAX_TOKENS,
    }
    names: set[str] = set()
    for function in functions:
        name = function["name"]
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name.encode()) > 64
            or name in names
        ):
            raise ValueError
        names.add(name)
    if functions:
        body["tools"] = [{"type": "function", "function": f} for f in functions]
    if len(_serialize(body).encode()) > REQUEST_BYTES:
        raise ValueError
    return body, names


class Gateway:
    def __init__(
        self,
        config: Config,
        access: Account,
        clock: Clock,
        pool: ClientSession,
        jobs: TaskGroup,
        answered: Answered = lambda _: None,
    ) -> None:
        self._config = config
        self._access = access
        self._clock = clock
        self._pool = pool
        self._jobs = jobs
        self._answered = answered
        self._active: set[Slot] = set()
        self._last: dict[Admission, int] = {}

    async def stream(
        self, session: Session, fence: Fence, prompt: Prompt, emit: Sink, functions: Functions = ()
    ) -> tuple[ToolCall, ...]:
        """Reserve without waiting. Return only while this very turn still owns the result."""
        # Interface 3 has no public admission accessor. Never accept a second,
        # independently supplied identity that could charge another live session.
        admission = session._admission
        principal = admission.principal
        if (
            isinstance(principal, DemoPrincipal)
            or prompt.scope != principal.scope
            or prompt.fence is not fence
            or fence.stream is not None
            or not session.live(fence)
            or self._pool.closed
            or fence.turn <= self._last.get(admission, 0)
        ):
            raise GatewayError("gateway unavailable")
        slot = principal.scope.household, principal.scope.device
        if slot in self._active or len(self._active) >= POOL_SIZE:
            raise GatewayError("gateway busy")
        try:
            body, names = _request(self._config.model, prompt, functions)
        except Exception:
            pass
        else:
            reply = Reply(names, tale=prompt.tale)
            attempt = _Attempt(session, fence, self._clock, tale=prompt.tale)
            return await self._run(attempt, admission, slot, body, reply, emit)
        raise GatewayError("invalid gateway request")

    async def _run(
        self,
        attempt: "_Attempt",
        admission: Admission,
        slot: Slot,
        body: dict[str, object],
        reply: Reply,
        emit: Sink,
    ) -> tuple[ToolCall, ...]:
        # Check for a conflicting provider before spending the turn. Arm for real
        # only at send, so cancellation during DNS has no provider marker.
        attempt.preflight()
        reservation = self._access.reserve_usage(admission, attempt.units)
        if reservation is None:
            raise GatewayError("gateway quota")
        self._active.add(slot)
        self._last = {a: n for a, n in self._last.items() if self._access.is_current(a)}
        self._last[admission] = attempt.fence.turn
        try:
            calls = await attempt.run(self._jobs, self._pool, self._config, body, reply, emit)
            self._answered(True)
        finally:
            self._access.settle_usage(reservation, 0 if attempt.refused else attempt.charge)
            if attempt.failed:
                self._answered(False)
            if attempt.lost is None:
                self._active.remove(slot)
            else:
                self._jobs.create_task(self._reclaim(attempt.lost, slot))
        # The provider answered in time, but closing the response may drop the fence.
        if not attempt.live:
            raise GatewayError("gateway expired")
        return calls

    async def _reclaim(self, lost: Event, slot: Slot) -> None:
        """Service-owned. The turn that aborted the transport is already gone."""
        await lost.wait()
        self._active.remove(slot)


class _Response(ClientResponse):
    """aiohttp closes the connection when start fails, before POST returns."""

    attempt: "_Attempt"

    async def start(self, connection: Connection) -> ClientResponse:
        try:
            return await super().start(connection)
        except BaseException as error:
            self.attempt.fail(error)
            raise


class _Request(ClientRequest):
    """The per-request middleware binds the turn before entering the connector."""

    attempt: "_Attempt"

    async def write_bytes(
        self, writer: AbstractStreamWriter, conn: Connection, content_length: int | None = None
    ) -> None:
        # aiohttp 3.14 coalesces headers with our nonempty, uncompressed JSON
        # body. Its body callback follows transport acceptance, before drain.
        writer.on_body_write = self.attempt.written
        await super().write_bytes(writer, conn, content_length)

    async def send(self, conn: Connection) -> ClientResponse:
        try:
            self.attempt.connected(conn)
            response = await super().send(conn)
        except BaseException as error:
            self.attempt.fail(error)
            raise
        assert isinstance(response, _Response)
        response.attempt = self.attempt
        self.attempt.response = response
        return response


class _Attempt:
    """One HTTP request, one cancellation hook, one deadline through validated [DONE].

    Inv: every failure reaches fail() in the step that detects it, before
    aiohttp or run() closes the connection. The turn never awaits cleanup.
    A Connection wrapper belongs to this request only until its release callback.
    Never abort a pooled connection already handed back by response EOF.
    """

    def __init__(self, session: Session, fence: Fence, clock: Clock, *, tale: bool) -> None:
        self._session = session
        self.fence = fence
        self._clock = clock
        self._deadline = clock.now + (TALE_US if tale else TOTAL_US)
        self._limits = TALE_LIMITS if tale else LIMITS
        self.units = TALE_UNITS if tale else ATTEMPT_UNITS
        self.response: ClientResponse | None = None
        self._connection: Connection | None = None
        self._hook: CancelHook | None = None
        # Created on abort. Set at connection_lost.
        self.lost: Event | None = None
        self.charge = 0
        self.refused = self.failed = False

    @property
    def live(self) -> bool:
        return self._session.live(self.fence)

    def preflight(self) -> None:
        hook = self._session.on_cancel(self.fence, "model", self._cancel)
        if hook is None:
            raise GatewayError("gateway unavailable")
        hook.release()

    async def __call__(self, request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
        assert isinstance(request, _Request)
        request.attempt = self
        return await handler(request)

    def connected(self, conn: Connection) -> None:
        # Register teardown before the final admission check. Even a denied
        # send must abort the freshly acquired TLS transport.
        self._connection = conn
        conn.add_callback(self._detached)
        self.check()
        self._hook = self._session.on_cancel(self.fence, "model", self._cancel)
        if self._hook is None:
            raise GatewayError("gateway unavailable")

    def _detached(self) -> None:
        """The response ended or the attempt already failed. No cancel remains to dispatch."""
        if self._hook is not None:
            self._hook.release()
        conn = self._connection
        # A graceful TLS close could linger untracked, so abort whatever the
        # pool will not keep, including a complete "Connection: close" reply.
        # aiohttp can close before POST returns (timeout or failed headers).
        # In aiohttp 3.14 close sets _released. Clean EOF can return the
        # connection before ClientResponse.start even assigns content.
        if (
            self.response is None
            or self.response._released
            or (conn is not None and conn.protocol is not None and conn.protocol.should_close)
        ):
            self._abort()
        self._connection = None

    def written(self, size: int, output_size: int) -> None:
        if size and not self.charge:
            self.charge = self.units
            self._session.mark(self.fence, "server_reply_dispatched")

    def _cancel(self, deadline: int) -> None:
        if not self._abort() or not self.charge:
            raise GatewayError("gateway disconnected")

    def _abort(self) -> bool:
        conn = self._connection
        if conn is None or conn.protocol is None or conn.transport is None:
            return False
        closed = conn.protocol.closed
        assert closed is not None
        self.lost = lost = Event()
        closed.add_done_callback(lambda future: self._gone(lost, future.exception()))
        conn.protocol.abort()
        return True

    @staticmethod
    def _gone(lost: Event, error: BaseException | None) -> None:
        """Even an error proves local loss, never remote completion."""
        lost.set()

    def check(self) -> None:
        if not self._session.live(self.fence):
            raise GatewayError("gateway expired")
        if self._clock.now >= self._deadline:
            raise TimeoutError

    def fail(self, error: BaseException) -> None:
        """Fence synchronously. The first detection wins and counts at most one timeout."""
        if not self._session.live(self.fence):
            return
        # Ours is a full queue behind us or a cancelled turn, and neither is the service.
        self.failed = not isinstance(error, (GatewayError, CancelledError))
        if isinstance(error, TimeoutError):
            self._session.trace.increment("timeouts")
        if self._hook is not None and not self.charge:
            # Nothing reached the provider, so no cancellation applies to it.
            self._hook.release()
        self._session._fail(self.fence)

    async def _expire(self) -> None:
        await wait_until(self._clock, self._deadline)
        self.fail(TimeoutError())

    async def run(
        self,
        jobs: TaskGroup,
        pool: ClientSession,
        config: Config,
        body: dict[str, object],
        reply: Reply,
        emit: Sink,
    ) -> tuple[ToolCall, ...]:
        # Service-owned, so that a cancelled turn has no timer to join.
        timer = jobs.create_task(self._expire())
        try:
            self.check()
            self.response = await pool.post(
                config.endpoint,
                json=body,
                middlewares=(self,),
                allow_redirects=False,
                timeout=self._limits,
                headers={
                    "Authorization": f"Bearer {config.key}",
                    "Accept": "text/event-stream",
                    "Accept-Encoding": "identity",
                },
            )
            if not self.charge:
                raise GatewayError("gateway request unwritten")
            return await self._read(self.response, reply, emit)
        except CancelledError as error:
            # Also from our own timer. The caller must never outlive the fence.
            self.fail(error)
            raise
        except Exception as error:
            self.fail(error)
            timed_out = isinstance(error, TimeoutError)
        finally:
            timer.cancel()
            if self.response is not None:
                self.response.close()
        # Raised outside the handlers, so no transport error is chained.
        raise GatewayError("gateway timeout" if timed_out else "gateway failed")

    async def _read(
        self, response: ClientResponse, reply: Reply, emit: Sink
    ) -> tuple[ToolCall, ...]:
        self.refused = response.status in UNPAID
        if response.status != 200 or response.content_type != "text/event-stream":
            raise ValueError
        events = Events()
        processed = 0
        while True:
            self.check()
            chunk = await response.content.read(4096)
            self.check()
            for data in events.feed(chunk, eof=not chunk):
                if data == "[DONE]":
                    calls = reply.finish()
                    self.check()
                    self.charge = reply.usage or self.units
                    return calls
                if text := reply.accept(data):
                    self.check()
                    if not self._session.mark(self.fence, "server_first_model_text"):
                        raise ValueError
                    if not emit(self.fence, text):
                        raise GatewayError("gateway backpressure")
            if not chunk:
                raise ValueError
            # A fully buffered response must not monopolize the turn loop.
            processed += len(chunk)
            if processed >= 4096:
                await sleep(0)
                processed = 0
