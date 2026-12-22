"""The real connector and sockets against a local HTTP server. Nothing here measures time."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import monotonic_ns

import pytest
from aiohttp import web

from mikrobi.providers.tts.azure import AzureSynthesizer, Config, open_azure
from mikrobi.providers.tts.text import Segment, Segmenter
from tests.sv_015.wire import CONFIG, VOICE, Run

pytestmark = pytest.mark.asyncio
type Reply = Callable[[web.Request, web.StreamResponse], Awaitable[None]]


class SystemClock:
    def __init__(self) -> None:
        self._origin = monotonic_ns()

    @property
    def now(self) -> int:
        return (monotonic_ns() - self._origin) // 1000

    async def delay(self, us: int) -> None:
        await asyncio.sleep(us / 1e6)


@asynccontextmanager
async def service(patch: pytest.MonkeyPatch, reply: Reply) -> AsyncIterator[AzureSynthesizer]:
    async def handle(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "audio/basic"})
        await response.prepare(request)
        await reply(request, response)
        return response

    app = web.Application()
    app.router.add_post("/cognitiveservices/v1", handle)
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/cognitiveservices/v1"
        patch.setattr(Config, "url", url)
        async with open_azure(CONFIG, VOICE, SystemClock()) as tts:
            yield tts
    finally:
        await runner.cleanup()


async def test_reply_is_spoken_over_one_connection(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    peers: set[object] = set()
    bodies: list[str] = []

    async def reply(request: web.Request, response: web.StreamResponse) -> None:
        assert request.transport is not None
        peers.add(request.transport.get_extra_info("peername"))
        bodies.append(await request.text())
        for size in (1, 6, 2001, 2):
            await response.write(bytes([len(bodies)]) * size)

    segmenter = Segmenter()
    segments = segmenter.feed("Ma 2026. december 22. van. Az ára 3,5 euró. ") + segmenter.finish()
    run = Run(SystemClock())  # type: ignore[arg-type]
    async with service(monkeypatch, reply) as tts, run.session.open():
        run.begin(tts, *segments)
        await run.finished.wait()
        assert tts.usage == 0
    assert len(peers) == 1 and len(bodies) == len(segments) == 2
    assert "Ma 2026. december 22. van." in bodies[0] and "Az ára 3,5 euró." in bodies[1]
    assert run.pcm == b"\1" * 2010 + b"\2" * 2010
    logged = caplog.text
    assert not any(secret in logged for secret in (CONFIG.key, CONFIG.region, VOICE.name, "euró"))


@pytest.mark.parametrize("stage", ["first", "body"])
async def test_abort_reaches_the_server(monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    started, gone = asyncio.Event(), asyncio.Event()

    async def reply(request: web.Request, response: web.StreamResponse) -> None:
        try:
            if stage == "body":
                await response.write(b"\1\2\3")
            started.set()
            await asyncio.Event().wait()
        finally:
            gone.set()

    run = Run(SystemClock())  # type: ignore[arg-type]
    if stage == "body":
        started_parts = asyncio.Event()
        run.after = started_parts.set
    else:
        started_parts = started
    async with service(monkeypatch, reply) as tts, run.session.open():
        fence = run.begin(tts, Segment(0, "Szia.", True))
        await started.wait()
        await started_parts.wait()
        assert run.session.peer_cancel(fence, "ack")
        await run.finished.wait()
        await gone.wait()
        await tts.idle.wait()
        assert run.pcm == (b"\1\2" if stage == "body" else b"") and run.peer.sent == ["ack"]
        assert run.session.trace.markers["server_tts_cancel_dispatched"] is not None
