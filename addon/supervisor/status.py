"""The page behind the Supervisor's ingress, and the health that its watchdog asks for.

    GET /        a page in Hungarian: numbers and fixed words, nothing that was said
    GET /livez   the event loop answers
    GET /readyz  200 while robots may connect, else 503

It has its own port, which config.yaml does not publish. Other add-ons could still reach it, so
only the address of the Supervisor gets an answer and everybody else 403. Nothing can be changed
here. The robot's port knows none of these routes.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from aiohttp import web

from addon.supervisor.spend import EURO, Day
from addon.v1.listener import Listener

PORT = 8099  # Also in config.yaml.
SUPERVISOR = "172.30.32.2"  # Fixed by Home Assistant, the same in every installation.
EVERYWHERE = "0.0.0.0"
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    "X-Content-Type-Options": "nosniff",
}
PAGE = """<!doctype html>
<html lang="hu"><meta charset="utf-8"><meta http-equiv="refresh" content="30">
<meta name="viewport" content="width=device-width"><title>Mikrobi</title>
<style>body{{font:1rem system-ui;margin:2rem;color-scheme:light dark}}
dt{{opacity:.7}}dd{{margin:0 0 1rem;font-size:1.3rem}}</style>
<h1>Mikrobi</h1><dl>{rows}</dl></html>"""

type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


@dataclass(slots=True)
class State:
    day: Day | None = None
    """None with the doubles, which cost nothing."""
    listener: Listener | None = None
    """None while robots cannot connect."""


def _euro(value: int) -> str:
    return f"{value / EURO:.2f} EUR".replace(".", ",")


def rows(state: State) -> dict[str, str]:
    listener, day = state.listener, state.day
    found = {"Szerver": "fut" if listener else "indul vagy leáll"}
    if listener:
        robots = sum(connection.session is not None for connection in listener.connections)
        found["Kapcsolódott robot"] = str(robots)
    if day is None:
        return found | {"Üzemmód": "próba, előre megírt válaszokkal, költség nélkül"}
    account = day.account
    if day.broken:
        talking = "nem, mert a mai költés nem menthető el"
    elif day.resting:
        talking = "most nem, a modell nem válaszol"
    else:
        talking = "nem, a mai keret elfogyott" if day.over else "igen"
    return found | {
        "Beszélgethet": talking,
        f"Mai költés ({account.day}), felső becslés": (
            f"{_euro(account.spent)} / {_euro(day.limit)}"
        ),
        "Mai fordulók": f"{account.turns} / {day.max_turns}",
    }


@asynccontextmanager
async def showing(
    state: State, *, address: str = EVERYWHERE, port: int = PORT, peer: str = SUPERVISOR
) -> AsyncIterator[int]:
    @web.middleware
    async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
        found = request.transport and request.transport.get_extra_info("peername")
        if not found or found[0] != peer:
            raise web.HTTPForbidden
        return await handler(request)

    async def page(request: web.Request) -> web.Response:
        shown = "".join(f"<dt>{name}<dd>{value}" for name, value in rows(state).items())
        text = PAGE.format(rows=shown)
        return web.Response(text=text, content_type="text/html", headers=HEADERS)

    async def live(request: web.Request) -> web.Response:
        return web.json_response({"live": True})

    async def ready(request: web.Request) -> web.Response:
        is_ready = state.listener is not None
        return web.json_response({"ready": is_ready}, status=200 if is_ready else 503)

    app = web.Application(middlewares=[guard])
    app.add_routes([web.get("/", page), web.get("/livez", live), web.get("/readyz", ready)])
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    await runner.setup()
    try:
        await web.TCPSite(runner, address, port).start()
        yield runner.addresses[0][1]
    finally:
        await runner.cleanup()
