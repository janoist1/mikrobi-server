"""The C++ robot turns its volume and tells its battery when somebody says so."""

import pytest

from mikrobi.language import pack
from tests.integration.interop.firmware import Build
from tests.integration.interop.relay import Call, relaying
from tests.integration.interop.rig import Run, serving, talk
from tests.integration.interop.scripted import ORDERS, played

pytestmark = pytest.mark.asyncio
SCRIPTED = "tests.integration.interop.scripted:orders"


async def converse(sim: Build, *flags: str) -> tuple[Run, Call]:
    steps = ["wait online"] + ["talk c3", "wait idle"] * len(ORDERS)
    async with serving(SCRIPTED) as server, relaying(server) as relay:
        run = await talk(sim.sim, relay, [*steps, "quit"], "--no-follow", *flags)
        (call,) = relay.calls
    run.check(turns_completed=len(ORDERS), replies_sounded=len(ORDERS))
    assert call.sent("S", "error") == call.sent("D", "error") == []
    return run, call


def lengths(call: Call) -> list[int]:
    """The tone voice tells the answers apart by their length."""
    return [m["samples"] for m in call.sent("S", "media_end")]


async def test_the_volume_and_the_battery_by_voice(sim: Build) -> None:
    run, call = await converse(sim)
    if "tools" not in call.ack["caps"]:  # 1.0.0-alpha.4 and older.
        hand = (pack.robot.HAND_VOLUME, pack.robot.HAND_BATTERY, pack.robot.HAND_VOLUME)
        assert lengths(call) == [played(text) for text in hand]
        assert call.sent("S", "call") == []
        return
    (offer,) = call.sent("D", "capabilities")
    assert offer["tools"][:2] == ["status", "volume"]  # A newer one can also be tuned.
    # The sim starts at 50 %.
    said = (pack.robot.changed(70), pack.robot.UNMEASURED, pack.robot.changed(35))
    assert lengths(call) == [played(text) for text in said]
    assert run.report["volume"] == 35
    calls, results = call.sent("S", "call"), call.sent("D", "result")
    # The first one is the state read of the server after the offer.
    names = ["status", "status", "volume", "status", "status", "volume"]
    assert [m["name"] for m in calls] == names
    assert [m["id"] for m in results] == [m["id"] for m in calls]
    assert {m["status"] for m in results} == {"ok"}


async def test_a_measured_battery_is_told(sim: Build) -> None:
    """A conversation of its own, because each one takes ten seconds of real time."""
    _, call = await converse(sim, "--battery", "80")
    assert lengths(call)[1] == played(pack.robot.charge(80, False))
    (told,) = {m["data"]["battery"] for m in call.sent("D", "result") if "battery" in m["data"]}
    assert told == 80
