"""What SV-023's registry and the job services leave to their caller: checked controls."""

import json
from pathlib import Path
from typing import Any

import pytest

from contracts.services.check import CONTROLS, read
from mikrobi.tools.registry.types import Code
from tests.harness.clock import settle
from tests.sv_021.rig import connected
from tests.sv_023.world import World


@pytest.mark.asyncio
async def test_only_checked_answers_reach_the_registry() -> None:
    async with connected() as room:
        world = World()
        identifier = world.start()
        await room.wake()
        await room.tell("capabilities", revision=1, tools=["status"])
        await room.tell("result", id=identifier, status="ok", turn=1)
        ((_, _), (message, raw)) = room.service
        assert message["id"] == identifier and json.loads(raw)["sid"] == room.sid == "s1"
        assert world.registry.complete(world.home, raw)
        assert world.status(identifier) is Code.OK


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"status": "fine"},
        {"status": 1},
        {"id": "a b"},
        {"id": None},
        {"sid": "s2"},
        {"data": []},
        {"turn": 2},
        {"turn": 0},
        {"v": 2},
        {"text": "x" * 2049},
        {"deep": [[[[[[[[1]]]]]]]]},
    ],
    ids=str,
)
async def test_a_bad_answer_ends_the_session_unseen(change: dict[str, Any]) -> None:
    async with connected() as room:
        await room.wake()
        fields = {"type": "result", "v": 1, "sid": "s1", "id": "a-1", "status": "ok"} | change
        await room.adapter.receive(json.dumps(fields))
        assert room.closed is not None and room.closed[1] in (1002, 1009)
        assert room.service == []


@pytest.mark.asyncio
async def test_an_answer_needs_the_capability() -> None:
    async with connected(caps=("half_duplex", "cancel", "playout")) as room:
        await room.tell("result", id="a-1", status="ok")
        assert room.closed == ("invalid_control", 1002) and room.service == []


SHARED = [
    case
    for case in read(Path("contracts/services/vectors/shapes.json"))["cases"]
    if case["sender"] == "D" and case["schema"] in CONTROLS - {"call"}
]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", SHARED, ids=lambda case: case["id"])
async def test_shared_service_cases(case: dict[str, Any]) -> None:
    """PR-016. An illegal control reaches neither the service nor a turn, and proves nothing."""
    async with connected() as room:
        await room.adapter.receive(json.dumps(case["value"]).encode(), raw_text=True)
        await settle()
        reached = [json.loads(raw) for _, raw in room.service] or room.kinds()
        if case["valid"]:
            notice = case["schema"] == "notify"
            assert reached == (["turn_end"] if notice else [case["value"]])
            assert room.closed is None and room.link.owner._confirmed
        else:
            assert room.closed == ("invalid_control", 1002) and reached == []
            assert not room.link.owner._confirmed and room.adapter._state is None


def test_the_shared_cases_hold_the_refinements() -> None:
    refused = {case["id"] for case in SHARED if not case["valid"]}
    assert refused >= {"result-8", "result-9", "job-missing", "filters-missing", "route-missing"}
