"""Azure Speech REST synthesis over one service-owned pool. See the package contract."""

from asyncio import Event, Task, TaskGroup, sleep
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from aiohttp import (
    ClientConnectionError,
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

from mikrobi.providers.tts.effect import State, Timbre, robot
from mikrobi.providers.tts.ports import PLAIN, RATE, Audio, SpeechError
from mikrobi.providers.tts.resolver import Resolver
from mikrobi.providers.tts.text import MAX_CHARS, Segment, Style, Voice, ssml
from mikrobi.sessions.core.ports import Clock, Fence, wait_until
from mikrobi.sessions.core.session import CancelHook, Session

# Windows granted to the provider. Time that the caller spends between parts is free.
RESPONSE_US = 8_000_000  # From entry to the response headers, including connect and one retry.
READ_US = 4_000_000  # Without a byte.
WAIT_US = 30_000_000  # All reads of a segment together, against a trickling peer.

SESSION_SLOTS = 2
KEEP_ALIVE_S = 60
READ_BYTES = 4800
MAX_SAMPLES = 120 * RATE
REFUSALS = ("text/", "application/json", "application/xml")


@dataclass(frozen=True, slots=True, repr=False)
class Config:
    region: str
    key: str

    def __post_init__(self) -> None:
        for value, limit in ((self.region, 32), (self.key, 256)):
            if not (value.isascii() and value.isalnum() and len(value) <= limit):
                raise ValueError("invalid speech configuration")

    @property
    def url(self) -> str:
        return f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/v1"


@asynccontextmanager
async def open_azure(
    config: Config, voice: Voice, clock: Clock, *, timbre: Timbre | None = None, slots: int = 4
) -> AsyncIterator["AzureSynthesizer"]:
    """Open once around all device sessions, on their loop."""
    async with TaskGroup() as jobs:
        resolver = Resolver(jobs)
        try:
            async with ClientSession(
                connector=TCPConnector(
                    limit=slots,
                    resolver=resolver,
                    use_dns_cache=False,
                    keepalive_timeout=KEEP_ALIVE_S,
                    # Racing addresses would add a join of the losers to a cancelled turn.
                    happy_eyeballs_delay=None,
                ),
                request_class=_Request,
                timeout=ClientTimeout(total=None, sock_connect=None),  # The clock decides.
                cookie_jar=DummyCookieJar(),
                auto_decompress=False,
                trust_env=False,
                # Pause the socket at 16 KiB, 0.3 s of unread PCM. The transport read
                # that crosses it is still kept whole, so this is not a hard bound.
                read_bufsize=8192,
            ) as http:
                tts = AzureSynthesizer(config, voice, clock, timbre, slots, http, jobs)
                try:
                    yield tts
                finally:
                    await tts.idle.wait()
        finally:
            resolver.cancel()


class AzureSynthesizer:
    def __init__(
        self,
        config: Config,
        voice: Voice,
        clock: Clock,
        timbre: Timbre | None,
        slots: int,
        http: ClientSession,
        jobs: TaskGroup,
    ) -> None:
        self._config = config
        self._voice = voice
        self._clock = clock
        self._timbre = timbre
        self._slots = slots
        self._http = http
        self._jobs = jobs
        self._busy: set[_Attempt] = set()
        self._freed = Event()
        self.idle = Event()
        self.idle.set()
        # The session accepts one hook per provider, but two segments may overlap.
        self._hooks: dict[Session, tuple[CancelHook, set[_Attempt]]] = {}

    @property
    def usage(self) -> int:
        """Slots held, including requests whose connection is still closing."""
        return len(self._busy)

    @asynccontextmanager
    async def speak(
        self,
        session: Session,
        fence: Fence,
        segment: Segment,
        style: Style = PLAIN,
        *,
        filler: bool = False,
    ) -> AsyncIterator[AsyncIterator[Audio]]:
        if not session.live(fence) or self._http.closed:
            raise SpeechError("speech unavailable")
        if not segment.text or len(segment.text) > MAX_CHARS:
            raise SpeechError("invalid speech segment")
        entered = [attempt.session for attempt in self._busy if not attempt.closed]
        if entered.count(session) >= SESSION_SLOTS or len(entered) >= self._slots:
            raise SpeechError("speech busy")
        attempt = _Attempt(
            self, self._jobs, session, fence, segment.index, self._clock, self._timbre, filler
        )
        self._busy.add(attempt)
        self.idle.clear()
        try:
            await attempt.request(self._http, self._config, ssml(segment, self._voice, style))
            yield attempt
        finally:
            attempt.close()

    def enlist(self, attempt: "_Attempt") -> None:
        """Pre: the attempt exclusively owns its connection. Post: the fence aborts it."""
        session = attempt.session
        if session not in self._hooks:
            live: set[_Attempt] = set()
            hook = session.on_cancel(
                attempt.fence, "tts", lambda deadline: self._cancel(session, live)
            )
            if hook is None:
                raise SpeechError("speech unavailable")
            self._hooks[session] = hook, live
        self._hooks[session][1].add(attempt)

    def dismiss(self, attempt: "_Attempt") -> None:
        hook, live = self._hooks.get(attempt.session, (None, set()))
        live.discard(attempt)
        if hook is not None and not live:
            hook.release()
            del self._hooks[attempt.session]

    def _cancel(self, session: Session, live: set["_Attempt"]) -> None:
        # The session has consumed the hook. Its next turn registers a new one.
        del self._hooks[session]
        cancelled = [attempt.abort() and attempt.sent for attempt in tuple(live)]
        if not any(cancelled):
            raise SpeechError("nothing to cancel")

    async def room(self) -> None:
        """Wait for connections of finished segments. Pre: the caller is counted already."""
        while len(self._busy) > self._slots:
            self._freed.clear()
            await self._freed.wait()

    def free(self, attempt: "_Attempt") -> None:
        self._busy.discard(attempt)
        self._freed.set()
        if not self._busy:
            self.idle.set()


class _Request(ClientRequest):
    """Bind the connection to its attempt before the first byte."""

    attempt: "_Attempt"

    async def write_bytes(
        self, writer: AbstractStreamWriter, conn: Connection, content_length: int | None = None
    ) -> None:
        # Called right after the transport has taken headers and body.
        writer.on_body_write = self.attempt.written
        await super().write_bytes(writer, conn, content_length)

    async def send(self, conn: Connection) -> ClientResponse:
        self.attempt.attach(conn)
        return await super().send(conn)


def _usable(response: ClientResponse) -> bool:
    """Plain PCM whose end is marked. Without framing a cut body would look complete."""
    headers = response.headers
    return (
        response.status == 200
        and not response.content_type.startswith(REFUSALS)
        and headers.get("Content-Encoding", "identity").lower() == "identity"
        and (
            "Content-Length" in headers or headers.get("Transfer-Encoding", "").lower() == "chunked"
        )
    )


class _Attempt:
    """One segment: at most two requests in sequence and one deadline.

    Leaving never waits for the transport, which could outlast the cutoff of
    the turn. The slot stays taken until every aborted connection is gone.

    A connection is exclusively ours from attach until aiohttp releases it. It
    may then serve another segment, so abort it afterwards only if it is closing.
    """

    def __init__(
        self,
        owner: AzureSynthesizer,
        jobs: TaskGroup,
        session: Session,
        fence: Fence,
        index: int,
        clock: Clock,
        timbre: Timbre | None,
        filler: bool,
    ) -> None:
        self.session = session
        self.fence = fence
        self.sent = False
        self._owner = owner
        self._jobs = jobs
        # A stream can retire while its turn stays live and must still fail.
        self._turn = session._latest
        self._trace = session.trace
        self._index = index
        self._clock = clock
        self._timbre = timbre
        self._state = State()
        self._filler = filler
        self._due: int | None = None
        self._timer: Task[None] | None = None
        self._wake = 0
        self._waited = 0
        self._conn: Connection | None = None
        self._released = self.closed = self._ended = False
        self._closing = 0
        self._response: ClientResponse | None = None
        self._tail = b""
        self._samples = 0

    # Connection ownership

    async def __call__(self, request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
        assert isinstance(request, _Request)
        request.attempt = self
        return await handler(request)

    def attach(self, conn: Connection) -> None:
        """Take the connection, then check the fence. A refusal still aborts it."""
        assert conn.protocol is not None
        self._protocol, self._transport = conn.protocol, conn.protocol.transport
        self._conn, self._released = conn, False
        conn.add_callback(self._detached)
        self._check()
        self._owner.enlist(self)

    def _detached(self) -> None:
        self._released = True
        self._owner.dismiss(self)

    def written(self, size: int, output_size: int) -> None:
        self.sent = True
        self._mark("server_synthesis_requested")

    def abort(self) -> bool:
        """Drop the connection without waiting for the peer, also in mid TLS shutdown."""
        conn, self._conn = self._conn, None
        if conn is None or self._transport is None:
            return False
        if self._released and not self._transport.is_closing():
            return False
        closed = self._protocol.closed
        if closed is None:
            return False
        self._closing += 1
        closed.add_done_callback(self._lost)
        self._transport.abort()
        return True

    def _lost(self, closed: Any) -> None:
        if not closed.cancelled():
            closed.exception()  # Any outcome proves the local close.
        self._closing -= 1
        self._settle()

    def _settle(self) -> None:
        if self.closed and not self._closing:
            self._owner.free(self)

    def _drop(self) -> None:
        self.abort()
        if self._response is not None:
            self._response.close()
        self._owner.dismiss(self)

    def close(self) -> None:
        self.closed = True
        self._due = None
        if self._timer is not None:
            self._timer.cancel()
        self._drop()
        self._settle()

    # Liveness and deadline

    def _mark(self, name: str) -> None:
        if not self._filler:
            self.session.mark(self.fence, name)

    def _check(self) -> None:
        if self.closed or not self.session.live(self.fence):
            raise SpeechError("speech expired")

    def _fail(self) -> None:
        # Fence at detection. The hook aborts the request in the same step.
        self.session._fail(self._turn)
        self.abort()

    def _arm(self, us: int) -> None:
        """Clear _due when the wait ends. The timer then lapses by itself."""
        self._due = due = self._clock.now + us
        if self._timer is not None and due < self._wake:
            self._timer.cancel()
            self._timer = None
        if self._timer is None:
            self._wake = due
            self._timer = self._jobs.create_task(self._watch())

    async def _watch(self) -> None:
        """The only judge of time. Data that arrived in time goes first."""
        while self._due is not None:
            self._wake = self._due
            await wait_until(self._clock, self._wake)
            await sleep(0)
            if self._due is not None and self._clock.now >= self._due:
                self._trace.increment("timeouts")
                self._fail()
                return
        self._timer = None

    # Request and PCM

    async def request(self, http: ClientSession, config: Config, body: str) -> None:
        self._arm(RESPONSE_US)
        await self._owner.room()
        self._check()
        if await self._post(http, config, body):
            self._drop()
            await self._post(http, config, body)
        self._due = None
        self._check()
        response = self._response
        if response is None:
            self._fail()
            raise SpeechError("speech request failed")
        if not _usable(response):
            self._fail()
            raise SpeechError("speech rejected")

    async def _post(self, http: ClientSession, config: Config, body: str) -> bool:
        """Return whether Azure closed the connection before a complete response head.

        It may have done so to a pooled one just before we wrote.
        """
        try:
            self._response = await http.post(
                config.url,
                data=body.encode(),
                middlewares=(self,),
                allow_redirects=False,
                headers={
                    "Ocp-Apim-Subscription-Key": config.key,
                    "Content-Type": "application/ssml+xml",
                    "X-Microsoft-OutputFormat": "raw-24khz-16bit-mono-pcm",
                    "Accept-Encoding": "identity",
                    "User-Agent": "mikrobi",
                },
            )
        except ClientConnectionError:
            return self._conn is not None
        except Exception:
            pass  # The missing response reports it without provider text.
        return False

    def __aiter__(self) -> AsyncIterator[Audio]:
        return self

    async def __anext__(self) -> Audio:
        if self._ended:
            raise StopAsyncIteration
        while True:
            # Buffered data is returned without suspension. Let an abort in between.
            await sleep(0)
            self._check()
            data = await self._read()
            self._check()
            if data is None or (not data and self._tail) or self._samples > MAX_SAMPLES:
                self._fail()
                raise SpeechError("speech incomplete")
            if not data:
                self._ended = True
                return Audio(self._index, self._samples, b"", final=True)
            data = self._tail + data
            whole = len(data) & ~1
            self._tail = data[whole:]
            if whole:
                return self._part(data[:whole])

    async def _read(self) -> bytes | None:
        """The next bytes, empty at a complete end and None on failure."""
        assert self._response is not None
        start = self._clock.now
        self._arm(max(0, min(READ_US, WAIT_US - self._waited)))
        try:
            return await self._response.content.read(READ_BYTES)
        except Exception:
            return None
        finally:
            self._due = None
            self._waited += self._clock.now - start

    def _part(self, pcm: bytes) -> Audio:
        self._mark("server_first_synthesis_pcm")
        if self._timbre is not None:
            pcm, self._state = robot(pcm, self._timbre, self._state)
        part = Audio(self._index, self._samples, pcm)
        self._samples += len(pcm) // 2
        return part
