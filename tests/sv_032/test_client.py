"""Answers that are not those of Home Assistant."""

import pytest
from aiohttp import web

from mikrobi.tools.home.client import STATE_BYTES, RestAssistant, _allowed, open_pool
from mikrobi.tools.home.ports import Sent
from tests.sv_032.house import LAMP, TOKEN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "word"),
    [
        (b"{", "ANSWER"),
        (b"[]", "ANSWER"),
        (b'{"entity_id": "light.other", "state": "on", "attributes": {}}', "ANSWER"),
        (b'{"entity_id": "light.lamp_one", "state": 1, "attributes": {}}', "ANSWER"),
        (b" " * (STATE_BYTES + 1), "ANSWER"),
        (None, "HTTP_302"),
    ],
)
async def test_no_state_is_made_up(answer: bytes | None, word: str) -> None:
    asked: list[str] = []
    words: list[str] = []

    async def handle(request: web.BaseRequest) -> web.Response:
        asked.append(request.path)
        if answer is None:
            return web.Response(status=302, headers={"Location": "/elsewhere"})
        return web.Response(body=answer)

    runner = web.ServerRunner(web.Server(handle, access_log=None))
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        async with open_pool() as pool:
            url = f"http://127.0.0.1:{runner.addresses[0][1]}/"
            rest = RestAssistant(pool, url, TOKEN, words.append)
            assert await rest.read(LAMP) is None
            if answer is None:
                assert await rest.call("turn_on", LAMP, {}) is Sent.UNCERTAIN
    finally:
        await runner.cleanup()
    assert set(words) == {word}
    assert "/elsewhere" not in asked, "the token follows no redirect"


@pytest.mark.parametrize(
    ("host", "plain"),
    [
        *((host, True) for host in (
            "127.0.0.1", "10.1.2.3", "172.16.0.1", "172.31.0.1", "192.168.0.1", "localhost",
            "homeassistant", "homeassistant.local", "HA.Home.Arpa",
        )),
        *((host, False) for host in (
            "8.8.8.8", "172.32.0.1", "192.169.0.1", "100.64.0.1", "example.com", "local.example",
            "xlocal.com", "134744072", "0x8080808", "8.8.2056", "010.0.0.1", "10.0.0.256",
            "example.com.",
        )),
    ],
)  # fmt: skip
def test_the_token_is_plain_text_only_at_home(host: str, plain: bool) -> None:
    assert _allowed(f"http://{host}:8123") is plain
    assert _allowed(f"https://{host}")
