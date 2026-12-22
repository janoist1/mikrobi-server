import asyncio
import socket
import ssl
import sys

import aiohttp
import pytest
from aiohttp import web

from tests.harness.contracts import Port
from tests.harness.fixtures import Run
from tests.harness.loopback import WebSocketPort, application, health, wss
from tests.harness.reference import Reference
from tests.harness.scenario import session as run_session
from tests.harness.transport import decode, encode
from tests.pr_005.model import Outcome
from tests.pr_005.roles import Device
from tools.gates.network import NetworkBlocked


@pytest.fixture
def forbidden() -> socket.socket:
    # Fail closed even under a direct pytest invocation without the gate hook.
    with pytest.raises(NetworkBlocked, match="numeric loopback"):
        sys.audit("socket.connect", None, ("192.0.2.1", 443))
    return socket.socket()


def test_fixture_egress_denied(forbidden: socket.socket) -> None:
    with forbidden, pytest.raises(NetworkBlocked, match="numeric loopback"):
        forbidden.connect(("192.0.2.1", 443))


def test_reject_other_major() -> None:
    with pytest.raises(Outcome, match="NEG-2"):
        decode('{"type":"hello_ack","v":2}', Device())


@pytest.mark.asyncio
async def test_loopback_http_and_websocket() -> None:
    """Exercise both halves of the post-TLS binding without storing a test key."""
    run = Run("normal", seed=5)
    accepted: asyncio.Future[Port] = asyncio.get_running_loop().create_future()
    finished = asyncio.Event()

    async def probe(request: web.Request) -> web.Response:
        return web.Response(status=204)

    app = application(accepted, finished)
    app.router.add_get("/readyz", probe)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        assert await health(port) == 204
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(
                f"ws://127.0.0.1:{port}/mikrobi/v1/", protocols=("mikrobi.v1",)
            ) as ws:
                await run_session(run, WebSocketPort(ws), await accepted, Reference())
            finished.set()
            async with session.get(f"http://127.0.0.1:{port}/mikrobi/v1/") as repeat:
                assert repeat.status == 409
    finally:
        finished.set()
        await runner.cleanup()
    assert run.trace.played == 480 and run.active == 0


@pytest.mark.asyncio
async def test_loopback_wss_rejects_plaintext() -> None:
    async def close(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(1)
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(close, "127.0.0.1", 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        with pytest.raises(aiohttp.ClientConnectionError):
            async with wss(port, ssl.create_default_context()):
                pytest.fail("plaintext accepted")


@pytest.mark.asyncio
async def test_wss_requires_verification() -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    with pytest.raises(ValueError):
        async with wss(443, context):
            pytest.fail("unvalidated host")


@pytest.mark.parametrize("way, stream", [("up", 1), ("down", 2)])
def test_media_matches_pinned_vector(way: str, stream: int) -> None:
    packet = Run("normal", seed=4).vectors.packets[way]
    fields = {
        "type": "media",
        "stream": stream,
        "seq": 0,
        "sample": 0,
        "final": False,
        "payload": packet[16:].hex(),
    }
    assert encode(fields, "s1") == packet


@pytest.mark.asyncio
async def test_wss_client_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the verified WSS request without needing an on-disk TLS identity."""
    from unittest.mock import AsyncMock, MagicMock

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    connection = MagicMock()
    connection.__aenter__.return_value.protocol = "mikrobi.v1"
    connection.__aenter__.return_value.send_bytes = AsyncMock()
    connect = MagicMock(return_value=connection)
    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", connect)
    async with wss(3000, context) as port:
        await port.send(b"fixture")
    connect.assert_called_once_with(
        "wss://127.0.0.1:3000/mikrobi/v1/",
        ssl=context,
        protocols=("mikrobi.v1",),
        max_msg_size=8192,
    )
    connection.__aenter__.return_value.send_bytes.assert_awaited_once()
    connection.__aenter__.return_value.protocol = None
    with pytest.raises(ValueError, match="subprotocol"):
        async with wss(3000, context):
            pytest.fail("missing protocol")
