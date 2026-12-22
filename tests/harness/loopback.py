"""Loopback-only aiohttp entry points. TLS trust is injected by the caller."""

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiohttp
from aiohttp import web

from tests.harness.contracts import Frame, Port, ServerSide
from tests.harness.fixtures import Run
from tests.harness.reference import Reference
from tests.harness.scenario import session


class WebSocketPort:
    def __init__(self, socket: aiohttp.ClientWebSocketResponse[bool] | web.WebSocketResponse[bool]):
        self.socket = socket

    async def send(self, frame: Frame) -> None:
        if isinstance(frame, str):
            await self.socket.send_str(frame)
        else:
            await self.socket.send_bytes(frame)

    async def receive(self) -> Frame:
        message = await self.socket.receive()
        if message.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
            if isinstance(message.data, str | bytes):
                return message.data
        raise EOFError

    async def close(self) -> None:
        await self.socket.close()


def origin(port: int) -> str:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid loopback port")
    return f"127.0.0.1:{port}"


async def health(port: int) -> int:
    async with aiohttp.ClientSession() as session:
        async with session.get(f"http://{origin(port)}/readyz", allow_redirects=False) as response:
            return response.status


@asynccontextmanager
async def wss(port: int, tls: ssl.SSLContext) -> AsyncIterator[Port]:
    if not tls.check_hostname or tls.verify_mode != ssl.CERT_REQUIRED:
        raise ValueError("verified TLS required")
    url = f"wss://{origin(port)}/mikrobi/v1/"

    async def deny_redirect(
        session: aiohttp.ClientSession, context: object, params: aiohttp.TraceRequestRedirectParams
    ) -> None:
        raise PermissionError("redirect denied")

    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(deny_redirect)
    async with aiohttp.ClientSession(trace_configs=[trace]) as session:
        async with session.ws_connect(
            url, ssl=tls, protocols=("mikrobi.v1",), max_msg_size=8192
        ) as ws:
            if ws.protocol != "mikrobi.v1":
                raise ValueError("unsupported subprotocol")
            yield WebSocketPort(ws)


def application(accepted: asyncio.Future[Port], finished: asyncio.Event) -> web.Application:
    """Hand off the upgraded socket. Both endpoints run under the same pump."""

    async def handle(request: web.Request) -> web.WebSocketResponse[bool]:
        if accepted.done():
            raise web.HTTPConflict
        socket = web.WebSocketResponse(protocols=("mikrobi.v1",), compress=False, max_msg_size=8192)
        if request.query_string or socket.can_prepare(request).protocol != "mikrobi.v1":
            raise web.HTTPBadRequest
        await socket.prepare(request)
        accepted.set_result(WebSocketPort(socket))
        await finished.wait()
        return socket

    app = web.Application()
    app.router.add_get("/mikrobi/v1/", handle, allow_head=False)
    return app


async def wss_exchange(
    run: Run,
    client_tls: ssl.SSLContext,
    server_tls: ssl.SSLContext,
    server: ServerSide | None = None,
) -> None:
    accepted: asyncio.Future[Port] = asyncio.get_running_loop().create_future()
    finished = asyncio.Event()
    runner = web.AppRunner(application(accepted, finished), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_tls).start()
        async with wss(runner.addresses[0][1], client_tls) as port:
            await session(run, port, await accepted, server or Reference())
    finally:
        finished.set()
        await runner.cleanup()
