"""Contract: no listener by default, loopback only when enabled."""

import asyncio
import json
import socket
from typing import Any

import pytest

from mikrobi.runtime.config import RuntimeConfig
from mikrobi.runtime.health import listening
from mikrobi.runtime.service import EXIT_CLEAN, Service


async def get(port: int, path: str) -> tuple[int, Any]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: test\r\nConnection: close\r\n\r\n".encode())
    head, _, body = (await reader.read()).partition(b"\r\n\r\n")
    writer.close()
    await writer.wait_closed()
    return int(head.split()[1]), json.loads(body)


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record every bind below the network guard, which already refuses other addresses."""
    addresses: list[Any] = []
    guarded = socket.socket.bind

    def bind(sock: socket.socket, address: Any) -> None:
        addresses.append(address)
        guarded(sock, address)

    monkeypatch.setattr(socket.socket, "bind", bind)
    return addresses


def test_health_reports_liveness_and_readiness(bound: list[Any]) -> None:
    async def scenario() -> None:
        ready = False
        async with listening(0, lambda: ready) as port:
            assert port is not None
            assert await get(port, "/livez") == (200, {"live": True})
            assert await get(port, "/readyz") == (503, {"ready": False})
            ready = True
            assert await get(port, "/readyz") == (200, {"ready": True})
        with pytest.raises(ConnectionRefusedError):
            await get(port, "/livez")

    asyncio.run(scenario())
    assert bound == [("127.0.0.1", 0)]


def test_default_service_binds_nothing(bound: list[Any]) -> None:
    async def scenario() -> int:
        service = Service(RuntimeConfig())
        running = asyncio.create_task(service.run())
        await asyncio.sleep(0)
        assert service.ready
        service.request_stop()
        return await running

    assert asyncio.run(scenario()) == EXIT_CLEAN
    assert bound == []
