"""An invented home on 127.0.0.1 that answers as Home Assistant does. No test knows a real one."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from aiohttp import web

TOKEN = "invented-token"
LAMP, HEATING, WARMTH = "light.lamp_one", "climate.heat_one", "sensor.warmth_one"
WEATHER = "weather.sky_one"
TOML = """
[h1]
url = "{url}"
[[h1.devices]]
name = "lámpa"
kind = "light"
entity = "light.lamp_one"
aliases = ["kislámpa"]
max = 80
[[h1.devices]]
name = "fűtés"
kind = "climate"
entity = "climate.heat_one"
min = 18
max = 24
[[h1.devices]]
name = "nappali hőmérséklet"
kind = "sensor"
entity = "sensor.warmth_one"
area = "nappali"
"""


class FakeHome:
    """`fault` says how the next services answer.

    "lost": it happens and the answer never comes. "stuck": nothing happens and no answer comes.
    "late": the answer is an error although it happened. A number is a status without an effect.
    """

    def __init__(self) -> None:
        self.states: dict[str, dict[str, Any]] = {
            LAMP: {"state": "off", "attributes": {}},
            HEATING: {
                "state": "heat",
                "attributes": {"temperature": 21.0, "current_temperature": 20.8},
            },
            WARMTH: {"state": "20.5", "attributes": {"unit_of_measurement": "°C"}},
        }
        self.forecasts: dict[str, list[dict[str, Any]]] = {}
        """The daily ones, for a test that has an entity of the weather."""
        self.asked: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.called = asyncio.Event()
        self.reads = 0
        self.refused = 0
        self.fault: str | int = ""
        self.unreadable = False
        self.url = ""

    def _known(self, request: web.Request) -> bool:
        known = request.headers.get("Authorization") == f"Bearer {TOKEN}"
        self.refused += not known
        return known

    async def read(self, request: web.Request) -> web.Response:
        self.reads += 1
        if not self._known(request):
            return web.Response(status=401)
        entity = request.match_info["entity"]
        if self.unreadable or entity not in self.states:
            return web.Response(status=404)
        return web.json_response({"entity_id": entity, **self.states[entity]})

    async def service(self, request: web.Request) -> web.Response:
        if not self._known(request):
            return web.Response(status=401)
        data = await request.json()
        self.calls.append((f"{request.match_info['domain']}.{request.match_info['name']}", data))
        if isinstance(self.fault, int):
            return web.Response(status=self.fault)
        if self.fault != "stuck":
            self._apply(request.match_info["name"], data)
        self.called.set()
        if self.fault in ("lost", "stuck"):
            await asyncio.sleep(60)
        return web.json_response([], status=500 if self.fault == "late" else 200)

    async def forecast(self, request: web.Request) -> web.Response:
        """As documented for a service that only returns data: without the query it is a 400."""
        if not self._known(request):
            return web.Response(status=401)
        data = await request.json()
        self.asked.append(data)
        entity = data.get("entity_id")
        if "return_response" not in request.query or data.get("type") != "daily":
            return web.Response(status=400)
        if self.fault == "stuck":
            await asyncio.sleep(60)
        if isinstance(self.fault, int) or entity not in self.forecasts:
            return web.Response(status=self.fault if isinstance(self.fault, int) else 500)
        found = {entity: {"forecast": self.forecasts[entity]}}
        return web.json_response({"changed_states": [], "service_response": found})

    def _apply(self, name: str, data: dict[str, Any]) -> None:
        state = self.states[data["entity_id"]]
        if name == "set_temperature":
            state["attributes"]["temperature"] = data["temperature"]
        else:
            on = "heat" if data["entity_id"] == HEATING else "on"
            state["state"] = on if name == "turn_on" else "off"
            if percent := data.get("brightness_pct"):
                state["attributes"]["brightness"] = round(percent * 255 / 100)


@asynccontextmanager
async def fake_home(home: FakeHome | None = None) -> AsyncIterator[FakeHome]:
    home = home or FakeHome()
    app = web.Application()
    app.router.add_get("/api/states/{entity}", home.read)
    app.router.add_post("/api/services/weather/get_forecasts", home.forecast)
    app.router.add_post("/api/services/{domain}/{name}", home.service)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        home.url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        yield home
    finally:
        await runner.cleanup()


def private(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o600)


def configure(folder: Path, url: str, *, token: str = TOKEN, toml: str = TOML) -> Path:
    folder.mkdir(mode=0o700, exist_ok=True)
    private(folder / "home.toml", toml.format(url=url))
    private(folder / "home-h1.token", token + "\n")
    return folder
