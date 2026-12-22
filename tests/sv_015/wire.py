"""Real aiohttp writer and parser over a scripted, socket-free connection."""

import asyncio
from collections.abc import Callable
from typing import Any, ClassVar

import pytest
from aiohttp import TCPConnector
from aiohttp.client_proto import ResponseHandler

from mikrobi.providers.tts import azure
from mikrobi.providers.tts.azure import AzureSynthesizer, Config
from mikrobi.providers.tts.ports import Audio, SpeechError, Synthesizer
from mikrobi.providers.tts.text import Segment, Voice
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import Clock
from tests.sv_006.test_session import Peer, make

CONFIG = Config("westtest", "synthetickey")
VOICE = Voice("hu-HU-TesztNeural")
HELLO = Segment(0, "Szia.", True)


class Wire(asyncio.Transport):
    """close() never completes, like TLS with a silent peer. abort() does unless held."""

    def __init__(self, held: bool = False) -> None:
        super().__init__({"sslcontext": True})  # aiohttp aborts idle TLS at shutdown.
        self.protocol = ResponseHandler(asyncio.get_running_loop())
        self.held = held
        self.closing = self.reject = self.lost = False
        self.aborts = 0
        self.requests: list[bytes] = []
        self.on_write: Callable[[], None] = lambda: None
        self.paused = False
        self.protocol.connection_made(self)

    def is_closing(self) -> bool:
        return self.closing

    def pause_reading(self) -> None:
        self.paused = True

    def resume_reading(self) -> None:
        self.paused = False

    def write(self, data: Any) -> None:
        if self.reject:
            raise ConnectionResetError
        self.on_write()
        self.requests.append(bytes(data))

    def writelines(self, lines: Any) -> None:
        self.write(b"".join(lines))

    def close(self) -> None:
        self.closing = True

    def abort(self) -> None:
        self.closing = True
        self.aborts += 1
        if not self.held:
            asyncio.get_running_loop().call_soon(self.drop)

    def drop(self, error: Exception | None = None) -> None:
        self.closing = True
        if not self.lost:
            self.lost = True
            self.protocol.connection_lost(error)

    def headers(self, status: str = "200 OK", kind: str = "audio/basic", extra: str = "") -> None:
        self.head(f"{extra}Transfer-Encoding: chunked\r\n", status, kind)

    def head(self, rest: str, status: str = "200 OK", kind: str = "audio/basic") -> None:
        self.protocol.data_received(
            f"HTTP/1.1 {status}\r\nContent-Type: {kind}\r\n{rest}\r\n".encode()
        )

    def body(self, *chunks: bytes, end: bool = False) -> None:
        for chunk in chunks:
            self.protocol.data_received(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
        if end:
            self.protocol.data_received(b"0\r\n\r\n")

    def reply(self, *chunks: bytes) -> None:
        self.headers()
        self.body(*chunks, end=True)


class Net:
    """Hand out the given wires in order. None stalls until the turn gives up."""

    given: ClassVar[list[Wire]] = []

    @classmethod
    def drop(cls) -> None:
        """Let a service exit that a failed test would otherwise hold forever."""
        while cls.given:
            cls.given.pop().drop()

    def __init__(self, patch: pytest.MonkeyPatch, *wires: Wire | None) -> None:
        self.wires = list(wires)
        self.given.extend(wire for wire in wires if wire is not None)
        self.opened = 0

        async def connect(*args: object, **kwargs: object) -> ResponseHandler:
            wire = self.wires[self.opened]
            self.opened += 1
            if wire is None:
                await asyncio.Event().wait()
                raise AssertionError
            return wire.protocol

        patch.setattr(TCPConnector, "_create_connection", connect)


class Failures(list[SpeechError]):
    """Every failure as raised. The turn's cancellation usually overtakes it at the caller."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        super().__init__()
        failures = self

        class Recorded(SpeechError):
            def __init__(self, reason: str) -> None:
                super().__init__(reason)
                if reason != "nothing to cancel":  # For the session hook only
                    failures.append(self)

        patch.setattr(azure, "SpeechError", Recorded)

    @property
    def reason(self) -> str | None:
        """The only one, with nothing chained that could carry provider text."""
        assert len(self) <= 1 and all(e.__cause__ is e.__context__ is None for e in self)
        return str(self[0]) if self else None


class Run:
    """One device session whose turn speaks the given segments in order."""

    def __init__(self, clock: Clock) -> None:
        self.peer = Peer()
        self.session = make(self.peer, clock)
        self.parts: list[Audio] = []
        self.after: Callable[[], None] = lambda: None
        self.gate = asyncio.Event()
        self.gate.set()
        self.finished = asyncio.Event()
        self.task: asyncio.Task[object] | None = None

    def begin(
        self, tts: Synthesizer, *segments: Segment, turn: int = 1, filler: bool = False
    ) -> Fence:
        async def work(fence: Fence) -> str:
            try:
                for segment in segments or (HELLO,):
                    await self.say(tts, fence, segment, filler)
            finally:
                self.finished.set()
            return "end"

        self.fence = self.session.start(turn, work, "cancel")
        return self.fence

    async def say(
        self, tts: Synthesizer, fence: Fence, segment: Segment = HELLO, filler: bool = False
    ) -> None:
        self.task = asyncio.current_task()
        async with tts.speak(self.session, fence, segment, filler=filler) as audio:
            async for part in audio:
                self.parts.append(part)
                self.after()
                await self.gate.wait()

    @property
    def pcm(self) -> bytes:
        return b"".join(part.pcm for part in self.parts)

    def marks(self) -> dict[str, int | None]:
        names = {
            "requested": "server_synthesis_requested",
            "pcm": "server_first_synthesis_pcm",
            "abort": "server_abort_received",
            "dispatched": "server_tts_cancel_dispatched",
            "stopped": "server_abort_local_work_stopped",
        }
        marks = self.session.trace.markers
        return {short: marks.get(name) for short, name in names.items()}


def idle(tts: AzureSynthesizer) -> bool:
    return tts.usage == 0 and not tts._hooks
