"""Session side of a recognizer that runs in a killable SV-052 worker."""

from asyncio import Event as Signal
from asyncio import TaskGroup
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from mikrobi.identity.principals import Redacted
from mikrobi.providers.asr import wire
from mikrobi.providers.asr.azure import Pipe, serve
from mikrobi.providers.asr.ports import Emit, Event, Failure, Kind, RecognitionError
from mikrobi.sessions.core.ports import Clock, Fence, WorkerLease, wait_until
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.core.writer import ABORT_US

# Longer than any turn that SV-012 allows: audio, start, drain, final, retry and exit.
LEASE_US = 42_000_000
# A child that heard the end of the link may still stop the SDK in order.
EXIT_US = 1_000_000


class Link(Protocol):
    """The parent's end of one private byte stream to one leased child.

    It must not be inherited by another child or be reachable by name, because
    it carries the provider key and speech.
    """

    async def send(self, data: bytes) -> None:
        """Write all bytes in order, or raise OSError."""
        ...

    async def receive(self, size: int) -> bytes:
        """Return exactly size bytes. Return fewer only at the end of the stream."""
        ...

    def close(self) -> None:
        """Close both directions now and wake a pending receive with the end of the stream."""
        ...


class LinkedLease(WorkerLease, Protocol):
    @property
    def link(self) -> Link:
        """The stream whose other end this lease's child was started with."""
        ...


class LinkedAdmission(Protocol):
    """SV-052 admission plus a data stream. Interface 3 does not offer one yet."""

    def try_acquire(
        self, fence: Fence, deadline_us: int, work: Callable[[Pipe], None]
    ) -> LinkedLease | None:
        """As WorkerAdmission, with the child's end of the link as the argument of work."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class AzureConfig(Redacted):
    """Injected by the owner. The region becomes part of a host name, so it is one plain label."""

    key: str
    region: str

    def __post_init__(self) -> None:
        for value in (self.key, self.region):
            if type(value) is not str or not (value.isascii() and value.isalnum()):
                raise ValueError("invalid speech configuration")
        if len(self.key) > 256 or len(self.region) > 32 or self.region != self.region.lower():
            raise ValueError("invalid speech configuration")


class WorkerRecognizer:
    """Recognizer port over one lease. Both attempts of a turn share the child.

    Pre: created for a live turn, used by one Recognition.
    Post: the child exits by itself after close. A child that hangs in the SDK
    is cancelled after 1 s, and a turn fence kills it inside the abort budget.
    Inv: no slot, no audio. A lost child is one FAILED event, never silence.
    """

    def __init__(
        self,
        session: Session,
        clock: Clock,
        fence: Fence,
        workers: LinkedAdmission,
        config: AzureConfig,
    ) -> None:
        self._session = session
        self._clock = clock
        self._fence = fence
        self._workers = workers
        self._config = config
        self._lease: LinkedLease | None = None
        self._emit: Emit | None = None
        self._taken = Signal()
        self._taken.set()
        self._closed = False

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        link = self._acquire() if self._lease is None else self._link()
        self._emit = emit
        await link.send(wire.pack_begin(self._config.key, self._config.region, phrases))

    async def write(self, pcm: bytes) -> None:
        link = self._link()
        self._taken.clear()
        await link.send(wire.pack(wire.Tag.AUDIO, pcm))
        await self._taken.wait()
        self._link()

    async def end(self) -> None:
        await self._link().send(wire.pack(wire.Tag.END))

    def close(self) -> None:
        self._closed = True
        self._emit = None
        self._taken.set()
        if self._lease is not None:
            self._lease.link.close()

    def _link(self) -> Link:
        if self._closed or self._lease is None:
            raise RecognitionError(Failure.PROVIDER)
        return self._lease.link

    def _acquire(self) -> Link:
        if self._closed:
            raise RecognitionError(Failure.FENCED)
        lease = self._workers.try_acquire(self._fence, self._clock.now + LEASE_US, serve)
        if lease is None:
            raise RecognitionError(Failure.BUSY)
        self._lease = lease
        if not self._session.spawn(self._fence, self._receive):
            lease.cancel(self._clock.now + ABORT_US)
            raise RecognitionError(Failure.FENCED)
        return lease.link

    async def _receive(self, fence: Fence) -> None:
        assert self._lease is not None
        try:
            await self._relay(self._lease.link)
        except Exception:
            pass  # A broken or malformed stream ends like a lost child.
        emit = self._emit
        self.close()
        if emit is not None:
            emit(Event(Kind.FAILED))
        async with TaskGroup() as group:
            overdue = group.create_task(self._cancel_overdue(self._lease))
            try:
                await self._lease.join()
            except TimeoutError:
                pass  # The pool has already failed the turn.
            overdue.cancel()

    async def _relay(self, link: Link) -> None:
        while header := await link.receive(wire.HEADER_BYTES):
            tag, size = wire.parse_header(header)
            body = await link.receive(size) if size else b""
            if len(body) != size or self._emit is None:
                return
            if tag is wire.Tag.EVENT:
                self._emit(wire.parse_event(body))
            elif tag is wire.Tag.TAKEN and not self._taken.is_set():
                self._taken.set()
            else:
                return

    async def _cancel_overdue(self, lease: LinkedLease) -> None:
        await wait_until(self._clock, self._clock.now + EXIT_US)
        lease.cancel(self._clock.now + ABORT_US)
