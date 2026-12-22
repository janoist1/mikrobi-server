"""The same path with the real gateway client. Only its HTTP transport is a double."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest

from mikrobi.dialogue.turn.turn import APOLOGIES
from mikrobi.providers.gateway.client import TOTAL_US
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from tests.integration.speech.rig import LONG, Path, missing, talking
from tests.sv_014.test_gateway import DONE, STOP, TOOLS, USAGE, Response, Rig, delta, start
from tests.sv_017.rig import SECOND

pytestmark = pytest.mark.asyncio
GOOD = delta(content="Napos idő lesz.") + STOP + USAGE + DONE


@asynccontextmanager
async def online(web: Rig) -> AsyncIterator[Path]:
    async with web.open() as gateway:
        rig = Path(web.clock, web.service)
        async with talking(LONG, lambda _, p: replace(p, gateway=gateway), rig):
            yield rig


async def ask(web: Rig, rig: Path, body: bytes) -> list[str]:
    web.response = Response()
    web.response.send(body)
    await rig.ask("Milyen idő lesz?")
    return await rig.run(TOTAL_US + SECOND)


async def test_answer_without_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    web = Rig(monkeypatch)
    async with online(web) as rig:
        for _ in range(2):
            assert (await ask(web, rig, GOOD))[-1] == "turn_end:ok:listen"
            assert missing(rig) == []
        assert len(web.requests) == 2
        assert all("tools" not in request["json"] for request in web.requests)
        usage = web.service.directory.inspect_device_usage("robot-0")
        assert usage.reserved == 0 and usage.used < ATTEMPT_UNITS


async def test_proposed_tool_call_has_no_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    web = Rig(monkeypatch)
    async with online(web) as rig:
        flow = await ask(web, rig, delta(tool_calls=[start("{}")]) + TOOLS + DONE)
        assert flow[-1] == "cancel:timeout"
        assert (await ask(web, rig, GOOD))[-1] == "turn_end:ok:listen"


async def test_stalled_gateway_times_out_after_its_window(monkeypatch: pytest.MonkeyPatch) -> None:
    web = Rig(monkeypatch)
    async with online(web) as rig:
        assert (await ask(web, rig, b""))[-1] == "cancel:timeout"
        marks = rig.markers()
        sent, ended = marks["server_reply_dispatched"], marks["server_abort_received"]
        assert sent is not None and ended is not None and ended - sent == TOTAL_US
        assert rig.session.trace.counters["timeouts"] == 1
        assert (await ask(web, rig, GOOD))[-1] == "turn_end:ok:listen"


async def test_spent_quota_sends_nothing_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    web = Rig(monkeypatch, quota=ATTEMPT_UNITS + 1)
    async with online(web) as rig:
        assert (await ask(web, rig, GOOD))[-1] == "turn_end:ok:listen"
        flow = await ask(web, rig, GOOD)
        assert f"cue:{APOLOGIES[0]}" in flow and flow[-1] == "turn_end:failed:idle"
        assert len(web.requests) == 1
