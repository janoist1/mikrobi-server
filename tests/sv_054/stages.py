"""The real adapters, each stalled at a chosen stage, with a witness below it.

ASR is SV-012 in two forms: Recognition over an in-process recognizer double,
and over WorkerRecognizer on the SV-052 pool. The gateway is SV-014, speech is
SV-015 played through SV-016. Doubles start at the connection, the link and the
child process. This file holds all the glue to them.
"""

import asyncio
import struct
from collections.abc import AsyncIterator, Awaitable, Callable
from signal import pause
from typing import Any

import pytest
from aiohttp import TCPConnector
from aiohttp.client_proto import ResponseHandler

from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.principals import Scope
from mikrobi.media.codec.opus import Format
from mikrobi.media.output.stream import OutputStream, Packet
from mikrobi.providers.asr import wire
from mikrobi.providers.asr.azure import Pipe
from mikrobi.providers.asr.phrases import PhraseSet
from mikrobi.providers.asr.ports import Emit, Event, Kind, Recognizer
from mikrobi.providers.asr.turn import Recognition
from mikrobi.providers.asr.worker import LinkedLease
from mikrobi.providers.cancel.contain import contained
from mikrobi.providers.gateway.client import Gateway
from mikrobi.providers.tts.ports import Synthesizer
from mikrobi.runtime_workers.link import Link
from mikrobi.runtime_workers.pool import Admission
from mikrobi.runtime_workers.process import Child
from mikrobi.sessions.core.ports import Clock, Fence, WorkerAdmission
from mikrobi.sessions.core.session import Session
from tests.sv_012.test_worker import Linked, MemoryLink
from tests.sv_014.test_gateway import TEXT
from tests.sv_014.test_teardown import SilentPeer
from tests.sv_015.wire import HELLO, Wire
from tests.sv_054.bench import Loop

type Publish = Callable[[Fence, str], bool]
type Work = Callable[[Session, Fence, Publish], Awaitable[None]]
# Before the request leaves there is nothing to cancel, so no witness and no marker.
UNSENT = ("lookup", "connect")
CHUNK = bytes(640)
SLOW_S = 0.15
# Stands for an SDK call that never returns. An isolated interpreter can import it too.
blocking = pause


class Trail:
    """Witness of one request. It exits when the connection and every user of it are gone."""

    def __init__(self, clock: Clock, operation: str | None = None, *, slow: bool = False) -> None:
        self.clock = clock
        self.dispatched: int | None = None
        self.operation = operation
        self.slow = slow
        self._holders = 0
        self._last: int | None = None
        self._severed = False
        self.stalled = asyncio.Event()

    @property
    def exited(self) -> int | None:
        return None if self._holders else self._last

    def cut(self) -> None:
        if self.dispatched is None:
            self.dispatched = self.clock.now

    def hold(self) -> None:
        self._holders += 1

    def release(self) -> None:
        self._holders -= 1
        self._last = self.clock.now

    def sever(self, lose: Callable[[], None]) -> None:
        """The adapter aborts its transport. Loss follows one pass later, as in asyncio."""

        def lost() -> None:
            lose()
            self.release()

        def abort() -> None:
            self.cut()
            loop.call_soon(lost)

        loop = asyncio.get_running_loop()
        if self._severed:
            return
        self._severed = True
        if self.slow:
            loop.call_later(SLOW_S, abort)
        else:
            abort()


def held(trail: Trail, work: Work) -> Work:
    """The witness also waits for the turn work of the request."""

    async def observed(session: Session, fence: Fence, publish: Publish) -> None:
        trail.hold()
        try:
            await work(session, fence, publish)
        finally:
            trail.release()

    return observed


# Speech recognition


class StalledRecognizer:
    """Holds a connection that never answers. Its last result arrives after the close."""

    def __init__(self, trail: Trail, stage: str) -> None:
        self.trail, self._stage = trail, stage
        self._lost = asyncio.Event()
        self._emit: Emit | None = None

    async def _pass(self, stage: str) -> None:
        if self._stage == stage:
            self.trail.stalled.set()
            await self._lost.wait()
            raise ConnectionError

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        self.trail.hold()
        self._emit = emit
        await self._pass("begin")

    async def write(self, pcm: bytes) -> None:
        await self._pass("write")

    async def end(self) -> None:
        if self._stage == "final":
            self.trail.stalled.set()

    def close(self) -> None:
        if self._emit is not None:
            emit, self._emit = self._emit, None
            loop = asyncio.get_running_loop()
            loop.call_later(0.05, emit, Event(Kind.FINAL, "késő", 20_000))
            self.trail.sever(self._lost.set)


class StalledLink(MemoryLink):
    """The child takes everything up to the stage and nothing after it."""

    def __init__(self, trail: Trail, stage: str) -> None:
        super().__init__()
        self._trail = trail
        self._tag = {"begin": wire.Tag.BEGIN, "write": wire.Tag.AUDIO, "final": wire.Tag.END}[stage]
        self.take = stage == "final"

    async def send(self, data: bytes) -> None:
        await super().send(data)
        if data[:1] == self._tag.value:
            self._trail.stalled.set()
            if self._tag is wire.Tag.BEGIN:
                await asyncio.Event().wait()


class Linking:
    """The data stream that SV-052 does not offer yet, over its real admission."""

    def __init__(self, admission: Admission, link: MemoryLink) -> None:
        self._admission, self._link = admission, link

    def try_acquire(
        self, fence: Fence, deadline_us: int, work: Callable[[Pipe], None]
    ) -> LinkedLease | None:
        lease = self._admission.try_acquire(fence, deadline_us, work)  # type: ignore[arg-type]
        return Linked(lease, self._link) if lease else None


def asr(recognizer: Recognizer, stage: str, clock: Clock, scope: Scope) -> Work:
    async def work(session: Session, fence: Fence, publish: Publish) -> None:
        heard = Recognition(session, clock, fence, recognizer, PhraseSet(scope))
        assert heard.feed(CHUNK)
        if stage != "final":
            await asyncio.Event().wait()
        result = await heard.finish(voiced_us=0)
        publish(fence, result.text)

    return work


# Speech output


class SpokenLine(Wire):
    """The far end of SV-015. It speaks one frame at most and then falls silent."""

    def __init__(self, trail: Trail, stage: str) -> None:
        super().__init__()
        self._trail, self._stage = trail, stage
        self.on_write = self._answer
        trail.hold()

    def _answer(self) -> None:
        if not self.requests:
            self._loop.call_soon(self._speak)

    @property
    def _loop(self) -> asyncio.AbstractEventLoop:
        return asyncio.get_running_loop()

    def _speak(self) -> None:
        if self._stage == "body":
            self.headers()
            self.body(bytes(960))
        self._trail.stalled.set()

    def abort(self) -> None:
        self.closing = True
        self.aborts += 1
        self._trail.sever(self.drop)


def packet(part: Packet) -> bytes:
    return struct.pack(">BBHIII", 1, part.padded, 0, 2, part.seq, part.sample) + part.payload


def tts(synthesizer: Synthesizer, clock: Clock) -> Work:
    async def work(session: Session, fence: Fence, publish: Publish) -> None:
        async with synthesizer.speak(session, fence, HELLO) as audio:

            async def pcm() -> AsyncIterator[bytes]:
                async for part in audio:
                    yield part.pcm

            stream = session.stream(fence, 2)
            fmt = Format(24_000, 20)
            out = OutputStream(session, stream, clock, fmt, packet, lambda *_: "end", "cancel")
            await out.play(pcm())

    return work


# The gateway


class GatewayLine(SilentPeer):
    """The provider's side of the real client."""

    def __init__(self, trail: Trail, stage: str) -> None:
        super().__init__()
        self.trail, self._stage = trail, stage
        self._loop = asyncio.get_running_loop()
        trail.hold()

    def write(self, data: object) -> None:
        super().write(data)
        self._answer()

    def writelines(self, lines: object) -> None:
        super().writelines(lines)
        self._answer()

    def _answer(self) -> None:
        if self.posts > 1:
            return
        if self._stage == "headers":
            self.trail.stalled.set()
            return
        self._loop.call_soon(self.headers)
        self._loop.call_soon(self.body, TEXT)
        if self._stage == "trickle":
            self._loop.call_later(5, self._trickle)

    def _trickle(self) -> None:
        """Bytes without text hold off the read limit until the total deadline."""
        if not self.closing:
            self.body(b": wait\n\n")
            self._loop.call_later(5, self._trickle)

    def abort(self) -> None:
        super().abort()
        self.trail.sever(lambda: self.protocol.connection_lost(None))


def model(gateway: Gateway, scope: Scope, trail: Trail) -> Work:
    async def work(session: Session, fence: Fence, publish: Publish) -> None:
        def emit(token: Fence, text: str) -> bool:
            trail.stalled.set()
            return publish(token, text)

        await gateway.stream(session, fence, Prompt(scope, fence, "Mi ez?", ""), emit)

    return work


def dial(
    patch: pytest.MonkeyPatch, lines: dict[str, tuple[Trail, str]]
) -> list[SpokenLine | GatewayLine]:
    """Connect by host. A host without a line goes the real way, up to its name lookup.
    The result holds the connections made, for the owner to end them after the judgment."""
    connect = TCPConnector._create_connection
    made: list[SpokenLine | GatewayLine] = []

    async def connected(self: Any, request: Any, *args: Any) -> ResponseHandler:
        for name, (trail, stage) in lines.items():
            if ("speech" in request.url.host) == (name == "tts"):
                if stage == "connect":
                    trail.stalled.set()
                    await asyncio.Event().wait()
                line = SpokenLine if name == "tts" else GatewayLine
                made.append(line(trail, stage))
                return made[-1].protocol
        return await connect(self, request, *args)

    patch.setattr(TCPConnector, "_create_connection", connected)
    return made


# Calls that nothing in this process can stop


class Killed:
    """A child interpreter as the witness sees it: signal sent, exit reaped."""

    def __init__(self, child: Child, trail: Trail) -> None:
        self._child, self._trail = child, trail
        self.link = child.link
        self.running = False

    def start(self) -> None:
        self.running = True
        self._trail.hold()
        self._child.start()

    async def entered(self) -> bool:
        entered = await self._child.entered()
        self._trail.stalled.set()
        return entered

    def terminate(self) -> None:
        self._child.terminate()

    def kill(self) -> None:
        self._child.kill()
        self._trail.cut()

    async def wait(self) -> int:
        status = await self._child.wait()
        if self.running:
            self.running = False
            self._trail.release()
        return status


class Phantom:
    """A child without a process. The kernel reports its exit `exit_us` after the kill."""

    def __init__(self, loop: Loop, exit_us: int) -> None:
        self._loop, self._exit_us = loop, exit_us
        self._gone = asyncio.Event()
        self.link: Link | None = None
        self.running = False

    def start(self) -> None:
        self.running = True

    async def entered(self) -> bool:
        return True

    def terminate(self) -> None:
        pass  # Native code does not see the polite signal.

    def kill(self) -> None:
        self._loop.arrive(self._exit_us, self._gone.set)

    async def wait(self) -> int:
        await self._gone.wait()
        self.running = False
        return -9


def native(workers: WorkerAdmission, provider: str) -> Work:
    async def work(session: Session, fence: Fence, publish: Publish) -> None:
        await contained(session, workers, fence, provider, 60_000_000, blocking)

    return work


def bare(loop: Loop, provider: str, call: Callable[[], object], trail: Trail) -> Work:
    """The same call in a thread. Its hook can only give up the wait."""

    async def work(session: Session, fence: Fence, publish: Publish) -> None:
        assert session.on_cancel(fence, provider, lambda _: trail.cut())
        job = loop.run_in_executor(None, call)
        trail.stalled.set()
        await job

    return work
