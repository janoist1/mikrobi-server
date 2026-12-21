"""Optional health listener. The address is fixed to loopback and cannot be configured."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

LOOPBACK = "127.0.0.1"


@asynccontextmanager
async def listening(port: int | None, ready: Callable[[], bool]) -> AsyncIterator[int | None]:
    """Serve health while the block runs and yield the bound port. No port, no socket."""
    if port is None:
        yield None
        return

    # Local, so that no other module can take the web server from here.
    from aiohttp import web

    async def live(_request: web.Request) -> web.Response:
        return web.json_response({"live": True})  # The event loop answered.

    async def readiness(_request: web.Request) -> web.Response:
        is_ready = ready()
        return web.json_response({"ready": is_ready}, status=200 if is_ready else 503)

    app = web.Application()
    app.add_routes([web.get("/livez", live), web.get("/readyz", readiness)])
    # The timeout is part of CLEANUP_SECONDS. The library default is 60 seconds.
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    await runner.setup()
    try:
        await web.TCPSite(runner, LOOPBACK, port).start()
        yield runner.addresses[0][1]
    finally:
        await runner.cleanup()
