"""Streams of other OpenAI-compatible gateways, and where plain HTTP may go."""

from dataclasses import replace

import pytest

from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, Reply
from tests.harness.clock import settle
from tests.sv_014.test_gateway import (
    CONFIG,
    DONE,
    STOP,
    TEXT,
    Rig,
    delta,
    event,
)

TOTAL = {"prompt_tokens": 90, "completion_tokens": 9, "total_tokens": 99}
SILENT: dict[str, object] = {"index": 0, "delta": {}}
FIRST = event(choices=[])


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [SILENT, SILENT | {"finish_reason": None}])
async def test_empty_first_event_and_empty_choice_beside_the_usage(
    monkeypatch: pytest.MonkeyPatch, choice: dict[str, object]
) -> None:
    rig = Rig(monkeypatch)
    run = rig.run
    async with rig.open() as gateway, run.session.open():
        usage = event(choices=[choice], usage=TOTAL)
        rig.response.send(FIRST + delta(role="assistant") + TEXT + STOP + usage + DONE)
        run.begin(gateway)
        await settle()
        assert run.peer.sent == ["end"] and run.text == ["Felhő"]
        assert rig.service.directory.inspect_device_usage("sim").used == 100


@pytest.mark.asyncio
async def test_report_without_the_output_count_costs_the_whole_reserve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It hides whether the output limit was kept."""
    rig = Rig(monkeypatch)
    run = rig.run
    async with rig.open() as gateway, run.session.open():
        rig.response.send(TEXT + STOP + event(choices=[], usage={"total_tokens": 99}) + DONE)
        run.begin(gateway)
        await settle()
        assert run.peer.sent == ["end"]
        assert rig.service.directory.inspect_device_usage("sim").used == ATTEMPT_UNITS + 1


@pytest.mark.parametrize(
    "body",
    [
        FIRST + FIRST,
        event(choices=[], usage=TOTAL),
        TEXT + FIRST,
        TEXT + STOP + event(choices=[SILENT]),
        TEXT + STOP + STOP,
        TEXT + STOP + event(choices=[SILENT] * 2, usage=TOTAL),
        TEXT + STOP + event(choices=[SILENT | {"index": False}], usage=TOTAL),
        TEXT + STOP + event(choices=[SILENT | {"index": 1}], usage=TOTAL),
        TEXT + STOP + event(choices=[SILENT | {"delta": {"content": "x"}}], usage=TOTAL),
        TEXT + STOP + event(choices=[SILENT | {"finish_reason": "stop"}], usage=TOTAL),
        TEXT + STOP + event(choices=[SILENT], usage=TOTAL) + event(choices=[], usage=TOTAL),
    ],
)
def test_nothing_else_became_legal(body: bytes) -> None:
    reply = Reply(set())
    *before, last = [part.removeprefix("data: ") for part in body.decode().split("\n\n")[:-1]]
    for data in before:
        reply.accept(data)
    with pytest.raises((ValueError, KeyError)):
        reply.accept(last)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:8080/v1",
        "http://192.0.2.7:8080/v1",
        "http://127.0.0.1.example.invalid/v1",
        "http://127.0.0.1:8080@example.invalid/v1",
        "http://127.0.0.1:8080?x/v1",
        "http://127.0.0.1:/v1",
        "http://127.0.0.1:0/v1",
        "http://127.0.0.1:65536/v1",
        "https://gateway.invalid:65536/v1",
        "https://gateway.invalid:x/v1",
        "https://gateway.invalid:443:443/v1",
        "http://127.0.0.1:0100000/v1",
        "http://127.0.0.2/v1",
        "http://[::1]/v1",
        "http:///v1",
        "ftp://127.0.0.1/v1",
        "https:///v1",
    ],
)
def test_plain_http_reaches_only_loopback(endpoint: str) -> None:
    for allowed in ("http://127.0.0.1:8080/v1", "http://127.0.0.1/v1", CONFIG.endpoint):
        assert replace(CONFIG, endpoint=allowed, loopback_http=True).endpoint == allowed
    for refused in ("http://127.0.0.1:8080/v1", endpoint):
        with pytest.raises(ValueError, match="^invalid gateway configuration$"):
            replace(CONFIG, endpoint=refused, loopback_http=refused is endpoint)
