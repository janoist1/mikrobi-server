"""Plain HTTP to a gateway in another add-on, and to nobody else."""

import asyncio
from dataclasses import replace

import pytest
from aiohttp import ThreadedResolver
from aiohttp.abc import ResolveResult

from mikrobi.providers.gateway.client import open_gateway
from mikrobi.providers.gateway.resolver import ADDONS, Resolver
from tests.harness.clock import Clock
from tests.sv_005.service import Service
from tests.sv_014.test_gateway import CONFIG


@pytest.mark.parametrize("host", ["local-gateway", "local-gateway:4000", "a0d7b954-some-gate:80"])
def test_an_addon_is_named_by_repository_and_slug(host: str) -> None:
    endpoint = f"http://{host}/v1"
    assert replace(CONFIG, endpoint=endpoint, container_http=True).plain
    for loopback in (False, True):
        with pytest.raises(ValueError, match="^invalid gateway configuration$"):
            replace(CONFIG, endpoint=endpoint, loopback_http=loopback)


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",  # The container itself. Nobody answers there.
        "172.30.33.5",
        "192.0.2.7",
        "[::1]",
        "3221225991",  # An address as one number.
        "localhost",
        "homeassistant",
        "supervisor",
        "gateway",
        "my-gateway.local",
        "my-gateway.example.invalid",
        "local-gateway.",
        "local-gateway@example.invalid",
        "local-gateway:0",
        "local_gateway",
        "-gateway",
        "",
    ],
)
def test_plain_http_reaches_no_other_host(host: str) -> None:
    with pytest.raises(ValueError, match="^invalid gateway configuration$"):
        replace(CONFIG, endpoint=f"http://{host}/v1", container_http=True)


def answer(address: str) -> ResolveResult:
    return ResolveResult(
        hostname="local-gateway", host=address, port=4000, family=0, proto=0, flags=0
    )


@pytest.mark.parametrize(
    ("found", "used"),
    [
        (["172.30.33.5"], ["172.30.33.5"]),
        (["192.0.2.7", "172.30.33.5", "fd0c:ac1e:2100::5"], ["172.30.33.5"]),
        (["172.30.32.1"], []),  # The host.
        (["172.30.34.1"], []),
        (["127.0.0.1"], []),
        (["192.0.2.7"], []),
        (["::ffff:172.30.33.5"], []),
    ],
)
@pytest.mark.asyncio
async def test_only_the_network_of_the_containers_is_used(
    monkeypatch: pytest.MonkeyPatch, found: list[str], used: list[str]
) -> None:
    async def look_up(*_: object) -> list[ResolveResult]:
        return [answer(address) for address in found]

    monkeypatch.setattr(ThreadedResolver, "resolve", look_up)
    async with asyncio.TaskGroup() as jobs:
        resolver = Resolver(jobs, within=ADDONS)
        if used:
            assert [one["host"] for one in await resolver.resolve("local-gateway", 4000)] == used
        else:
            with pytest.raises(OSError, match="^gateway lookup failed$"):
                await resolver.resolve("local-gateway", 4000)
        # Any other gateway goes by its certificate, wherever it is.
        assert len(await Resolver(jobs).resolve("gateway.invalid", 443)) == len(found)


@pytest.mark.parametrize(
    ("endpoint", "within"),
    [("http://local-gateway:4000/v1", ADDONS), ("https://local-gateway:4000/v1", "")],
)
@pytest.mark.asyncio
async def test_plain_http_always_comes_with_the_check(
    monkeypatch: pytest.MonkeyPatch, endpoint: str, within: str
) -> None:
    made: list[str] = []

    class Recorded(Resolver):
        def __init__(self, group: asyncio.TaskGroup, *, within: str = "") -> None:
            made.append(within)
            super().__init__(group)

    monkeypatch.setattr("mikrobi.providers.gateway.client.Resolver", Recorded)
    config = replace(CONFIG, endpoint=endpoint, container_http=True)
    async with open_gateway(config, Service().access, Clock()):
        assert made == [within]
