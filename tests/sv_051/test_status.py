"""The page behind the ingress: who gets it, what it says, and that it is not on the robot's port."""

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import ClientSession, TCPConnector

from addon.supervisor.spend import EURO, Day
from addon.supervisor.status import State, showing
from addon.v1.house import House
from addon.v1.listener import listening
from addon.v1.providers import SETS

LOOPBACK = "127.0.0.1"
NOON = 1_768_046_400_000
pytestmark = pytest.mark.asyncio


async def get(port: int, path: str = "/", method: str = "GET", **headers: str) -> tuple[int, str]:
    async with (
        ClientSession() as client,
        client.request(method, f"http://{LOOPBACK}:{port}{path}", headers=headers) as reply,
    ):
        return reply.status, await reply.text()


async def test_only_the_supervisor_gets_an_answer() -> None:
    async with showing(State(), address=LOOPBACK, port=0) as port:
        for path in ("/", "/livez", "/readyz", "/none"):
            forged = {"X-Forwarded-For": "172.30.32.2", "X-Ingress-Path": "/"}
            assert await get(port, path) == await get(port, path, **forged)
            assert (await get(port, path))[0] == 403


async def test_health_and_the_page() -> None:
    state = State()
    async with showing(state, address=LOOPBACK, port=0, peer=LOOPBACK) as port:
        assert (await get(port, "/livez"))[0] == 200 and (await get(port, "/readyz"))[0] == 503
        assert "indul vagy leáll" in (await get(port))[1] and "próba" in (await get(port))[1]
        listener: Any = SimpleNamespace(shared=SimpleNamespace(memories={}, utc_ms=lambda: NOON))
        state.listener, state.day = listener, Day(2 * EURO, 1, lambda: NOON)
        assert (await get(port, "/readyz"))[0] == 200
        status, page = await get(port)
        assert status == 200 and "<dt>Szerver</dt><dd>fut</dd>" in page
        assert "2026-01-10" in page and "0,00 EUR / 2,00 EUR" in page and "0 / 1" in page
        assert "<dt>Beszélgethet</dt><dd>igen" in page
        state.day.start_turn()
        assert "a mai keret elfogyott" in (await get(port))[1]
        state.day.broken = True
        assert "nem menthető el" in (await get(port))[1]
        state.day = Day(2 * EURO, 9, lambda: NOON)
        for _ in range(3):
            state.day.answered(False)
        assert "a modell nem válaszol" in (await get(port))[1]
        for method in ("POST", "PUT", "DELETE"):
            assert (await get(port, method=method))[0] == 405


async def test_the_port_of_the_robot_has_no_page(loopback_tls: Any) -> None:
    client, server = loopback_tls
    async with (
        listening(House(1), server, SETS["doubles"]) as listener,
        ClientSession(connector=TCPConnector(ssl=client)) as session,
    ):
        for path in ("/", "/livez", "/readyz"):
            async with session.get(f"https://{listener.authority}{path}") as reply:
                assert reply.status == 404 and await reply.text() == ""
