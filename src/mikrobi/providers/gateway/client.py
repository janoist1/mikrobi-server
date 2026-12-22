"""One service-owned pool. See the package contract."""

from asyncio import Event, TaskGroup, sleep
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from json import dumps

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
from mikrobi.identity.admission import AccessControl, Admission
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.providers.gateway.resolver import Resolver
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS, Events, Reply, ToolCall
from mikrobi.sessions.core.ports import Clock, Fence, wait_until
from mikrobi.sessions.core.session import Session

TOTAL_US = 20_000_000
POOL_SIZE = 2
# Book a conservative byte allowance plus template overhead and completion tokens.
REQUEST_BYTES = ATTEMPT_UNITS - MAX_TOKENS - 1024
type Sink = Callable[[Fence, str], bool]
type Functions = tuple[dict[str, object], ...]


@dataclass(frozen=True, slots=True, repr=False)
class Config:
    endpoint: str
    model: str
    key: str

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
            or not self.endpoint.startswith("https://")
            or not self.endpoint[8:].split("/")[0]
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
    config: Config, access: AccessControl, clock: Clock
) -> AsyncIterator["Gateway"]:
    async with (
        TaskGroup() as jobs,
        ClientSession(
            connector=TCPConnector(limit=POOL_SIZE, resolver=Resolver(jobs), use_dns_cache=False),
            request_class=_Request,
            timeout=ClientTimeout(total=TOTAL_US / 1e6, connect=5, sock_read=10),
            cookie_jar=DummyCookieJar(),
            json_serialize=_serialize,
            auto_decompress=False,
            trust_env=False,
        ) as pool,
    ):
        yield Gateway(config, access, clock, pool)


def _request(
    model: str, prompt: Prompt, functions: Functions
) -> tuple[dict[str, object], set[str]]:
    if (
        len(functions) > 32
        or len(prompt.text) + len(prompt.context) > REQUEST_BYTES
        or not prompt.text.strip()
    ):
        raise ValueError
    body: dict[str, object] = {
        "model": model,
        "messages": prompt.messages(),
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": MAX_TOKENS,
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
        self, config: Config, access: AccessControl, clock: Clock, pool: ClientSession
    ) -> None:
        self._config = config
        self._access = access
        self._clock = clock
        self._pool = pool
        self._active: set[str] = set()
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
        home = principal.scope.household
        if home in self._active or len(self._active) >= POOL_SIZE:
            raise GatewayError("gateway busy")
        try:
            body, names = _request(self._config.model, prompt, functions)
        except Exception:
            pass
        else:
            return await self._run(session, fence, admission, home, body, names, emit)
        raise GatewayError("invalid gateway request")

    async def _run(
        self,
        session: Session,
        fence: Fence,
        admission: Admission,
        home: str,
        body: dict[str, object],
        names: set[str],
        emit: Sink,
    ) -> tuple[ToolCall, ...]:
        attempt = _Attempt(session, fence, self._clock)
        # Check for a conflicting provider before spending the turn. Arm for real
        # only at send, so cancellation during DNS has no provider marker.
        attempt.preflight()
        reservation = self._access.reserve_usage(admission, ATTEMPT_UNITS)
        if reservation is None:
            raise GatewayError("gateway quota")
        self._active.add(home)
        self._last = {a: n for a, n in self._last.items() if self._access.is_current(a)}
        self._last[admission] = fence.turn
        try:
            calls = await attempt.run(self._pool, self._config, body, Reply(names), emit)
        finally:
            self._access.settle_usage(reservation, attempt.charge)
            await attempt.release(lambda: self._active.remove(home))
        # The provider answered in time, but the fence may have fallen during timer join.
        if not session.live(fence):
            raise GatewayError("gateway expired")
        return calls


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
        self.attempt.connected(conn)
        response = await super().send(conn)
        self.attempt.response = response
        return response


class _Attempt:
    """One HTTP request, one cancellation hook, one deadline through validated [DONE].

    A Connection wrapper belongs to this request only until its release callback.
    Never abort a pooled connection already handed back by response EOF.
    """

    def __init__(self, session: Session, fence: Fence, clock: Clock) -> None:
        self._session = session
        self._fence = fence
        self._clock = clock
        self._deadline = clock.now + TOTAL_US
        self.response: ClientResponse | None = None
        self._connection: Connection | None = None
        self._closing: Event | None = None
        self._release: Callable[[], None] | None = None
        self.charge = 0

    def preflight(self) -> None:
        hook = self._session.on_cancel(self._fence, "model", self._cancel)
        if hook is None:
            raise GatewayError("gateway unavailable")
        hook.release()

    async def __call__(self, request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
        assert isinstance(request, _Request)
        request.attempt = self
        return await handler(request)

    def connected(self, conn: Connection) -> None:
        self._connection = conn

        def detached() -> None:
            if hook is not None:
                hook.release()
            # aiohttp can close before POST returns (timeout or failed headers).
            # In aiohttp 3.14 close sets _released. Clean EOF can return the
            # connection before ClientResponse.start even assigns content.
            if (
                self.response is None
                or self.response._released
                or (conn.protocol is not None and conn.protocol.should_close)
            ):
                self._abort()
            self._connection = None

        # Register teardown before the final admission check. Even a denied
        # send must abort the freshly acquired TLS transport.
        hook = None
        conn.add_callback(detached)
        self.check()
        hook = self._session.on_cancel(self._fence, "model", self._cancel)
        if hook is None:
            raise GatewayError("gateway unavailable")

    def written(self, size: int, output_size: int) -> None:
        if size and not self.charge:
            self.charge = ATTEMPT_UNITS
            self._session.mark(self._fence, "server_reply_dispatched")

    def _cancel(self, deadline: int) -> None:
        if not self._abort() or not self.charge:
            raise GatewayError("gateway disconnected")

    def _abort(self) -> bool:
        conn = self._connection
        if conn is None or conn.protocol is None or conn.transport is None:
            return False
        protocol = conn.protocol
        closed = protocol.closed
        if closed is not None:
            self._closing = Event()
            closed.add_done_callback(lambda future: self._lost(future.exception()))
        protocol.abort()
        return True

    def _lost(self, error: BaseException | None) -> None:
        # Even an error proves local connection_lost. Never report peer completion.
        assert self._closing is not None
        self._closing.set()
        if self._release is not None:
            self._release()

    async def release(self, free: Callable[[], None]) -> None:
        if self._closing is None or self._closing.is_set():
            free()
            return
        # A second cancellation may interrupt the waiter. Capacity still belongs
        # to the connection_lost callback until the transport actually exits.
        self._release = free
        await self._closing.wait()

    def check(self) -> None:
        if not self._session.live(self._fence):
            raise GatewayError("gateway expired")
        if self._clock.now >= self._deadline:
            self._timeout()
            raise TimeoutError

    def _timeout(self) -> None:
        # The timer and an already-ready read can notice the same expiry.
        if self._session.live(self._fence):
            self._session.trace.increment("timeouts")
            self._session._fail(self._fence)

    async def _expire(self) -> None:
        await wait_until(self._clock, self._deadline)
        self._timeout()
        raise TimeoutError

    async def run(
        self, pool: ClientSession, config: Config, body: dict[str, object], reply: Reply, emit: Sink
    ) -> tuple[ToolCall, ...]:
        timed_out = False
        try:
            async with TaskGroup() as group:
                timer = group.create_task(self._expire())
                try:
                    self.check()
                    self.response = await pool.post(
                        config.endpoint,
                        json=body,
                        middlewares=(self,),
                        allow_redirects=False,
                        headers={
                            "Authorization": f"Bearer {config.key}",
                            "Accept": "text/event-stream",
                            "Accept-Encoding": "identity",
                        },
                    )
                    if not self.charge:
                        raise GatewayError("gateway request unwritten")
                    calls = await self._read(self.response, reply, emit)
                except TimeoutError:
                    self._timeout()
                    raise
                finally:
                    timer.cancel()
                    if self.response is not None:
                        self.response.close()
        except ExceptionGroup as errors:
            timed_out = errors.subgroup(TimeoutError) is not None
        else:
            return calls
        if timed_out:
            raise GatewayError("gateway timeout")
        raise GatewayError("gateway failed")

    async def _read(
        self, response: ClientResponse, reply: Reply, emit: Sink
    ) -> tuple[ToolCall, ...]:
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
                    self.charge = reply.usage or ATTEMPT_UNITS
                    return calls
                if text := reply.accept(data):
                    self.check()
                    if not self._session.mark(self._fence, "server_first_model_text"):
                        raise ValueError
                    self._deliver(emit, text)
            if not chunk:
                raise ValueError
            # A fully buffered response must not monopolize the turn loop.
            processed += len(chunk)
            if processed >= 4096:
                await sleep(0)
                processed = 0

    def _deliver(self, emit: Sink, text: str) -> None:
        accepted = False
        try:
            accepted = emit(self._fence, text)
        finally:
            # The session owns the negotiated failure control. Purge now,
            # before timer join can let a sibling post another cue.
            if not accepted:
                self._session._fail(self._fence)
        if not accepted:
            raise GatewayError("gateway backpressure")
