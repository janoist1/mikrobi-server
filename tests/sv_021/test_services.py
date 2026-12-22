"""What SV-023's registry leaves to its caller: checked controls and a window in full."""

import json
from itertools import product
from typing import Any

import pytest

from mikrobi.tools.registry.types import Code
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


def early_us(rounded: Any, extra_ms: int) -> int:
    """The worst early end of a 10 ms window over all phases, with this integer clock."""
    worst = 0
    for opened, late in product(range(0, 1000, 100), range(-1000, 1, 100)):
        world = World()
        world.now = rounded(5000 + opened)
        identifier = world.start(ttl=10 + extra_ms)
        world.now = rounded(5000 + opened + 10_000 + late - 1)
        if not world.answer(identifier):
            worst = max(worst, 1 - late)
    return worst


def test_the_window_of_a_call_never_closes_early() -> None:
    """The deadline is `now_ms() + ttl`, and one clock serves both ends of the window.

    Rounding up therefore does not help: it also makes the answer look late. A clock that
    rounds down needs one more millisecond in the ttl. SV-063 has to compose it like this.
    """

    def up(us: int) -> int:
        return -(-us // 1000)

    def down(us: int) -> int:
        return us // 1000

    assert early_us(down, extra_ms=1) == 0
    assert early_us(up, extra_ms=1) == 0
    assert early_us(up, extra_ms=0) > 800 and early_us(down, extra_ms=0) > 800
