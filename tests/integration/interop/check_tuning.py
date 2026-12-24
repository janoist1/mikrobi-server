"""The C++ robot takes a new hearing while it runs, and nothing of it during a turn.

The server is in this process, because its page gets to the robot through the listener.
"""

import asyncio
from asyncio.subprocess import Process
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

import pytest

from addon.v1.__main__ import certify, server_tls
from addon.v1.house import House
from addon.v1.listener import Listener, listening
from addon.v1.providers import SETS
from addon.v1.reads import Desk
from mikrobi.tools.registry.methods import AUDIO_GET, AUDIO_SET
from mikrobi.tools.registry.types import Code
from mikrobi.tools.robot.hearing import Hearing, Tuned
from tests.integration.interop.firmware import Build
from tests.integration.interop.rig import Server, talk
from tests.pr_030.private import until

pytestmark = pytest.mark.asyncio


class Here:
    """In place of the server's process. It lives as long as this one."""

    async def wait(self) -> int:
        await asyncio.Event().wait()
        return 0


@asynccontextmanager
async def serving() -> AsyncIterator[tuple[Listener, Server]]:
    with TemporaryDirectory(prefix="interop-") as made:
        root = Path(made)
        certify(root)
        house = House(1)
        house.write(root)
        async with listening(house, server_tls(root), SETS["doubles"]) as listener:
            facts = {
                "authority": listener.authority,
                "ca": root / "ca.crt",
                "credentials": root,
                "robots": house.robots[0].name,
            }
            yield listener, Server(facts, cast(Process, Here()))


async def heard(desk: Desk) -> Hearing:
    found = await desk.hearing()
    assert found is not None
    return found


async def values(desk: Desk) -> dict[str, int]:
    return {name: knob.value for name, knob in (await heard(desk)).knobs.items()}


async def tune(desk: Desk) -> None:
    before = await heard(desk)
    assert {k.name: (k.value, k.low, k.high, k.step) for k in before.knobs.values()} == {
        "speech_gain": (100, 100, 1600, 50),
        "hold": (200, 100, 1000, 50),
    }
    tuned = await desk.tune(before.revision, ("speech_gain", 1600))
    assert isinstance(tuned, Tuned) and not tuned.waits
    assert await desk.tune(before.revision, ("hold", 300)) is Code.INVALID, "an old page"
    now = await heard(desk)
    for refused in (("hold", 1050), ("hold", 301), ("wake_a", 800)):
        assert await desk.tune(now.revision, refused) is Code.INVALID
    assert await values(desk) == {"speech_gain": 1600, "hold": 200}
    tuned = await desk.tune(now.revision, None)
    assert isinstance(tuned, Tuned) and not tuned.waits
    assert await values(desk) == {"speech_gain": 100, "hold": 200}


async def tune_in_a_turn(desk: Desk) -> Hearing:
    """Change the hold again and again, until the robot says that the change waits.

    Not faster, because both sides remember 64 changes for 15 minutes and take no more.
    """
    waits, wanted = False, 0
    while not waits:
        now = await heard(desk)
        wanted = 350 if now.knobs["hold"].wanted == 300 else 300
        tuned = await desk.tune(now.revision, ("hold", wanted))
        assert isinstance(tuned, Tuned)
        waits = tuned.waits
        await asyncio.sleep(0.25)
    now = await heard(desk)
    assert now.knobs["hold"].wanted == wanted != now.knobs["hold"].value
    for _ in range(400):  # Twenty seconds, and the turn takes less than ten.
        now = await heard(desk)
        if now.knobs["hold"].value == wanted:
            break
        await asyncio.sleep(0.05)
    else:
        pytest.fail("it never came into force")
    return now


ALONE = ["talk c3", "wait idle", "sleep 3000"]
FOLLOWED = ["talk c3", "wait playing", "wait listening", "say c31", "wait playing", "cancel"]


@pytest.mark.parametrize("follows", [False, True])
async def test_the_hearing_is_tuned_between_the_turns(follows: bool, sim: Build) -> None:
    turns = [*FOLLOWED, "wait idle", "sleep 500"] if follows else ALONE
    steps = ["wait online", "sleep 3000", *turns, "quit"]
    flags = [] if follows else ["--no-follow"]
    async with serving() as (listener, server):
        talking = asyncio.create_task(talk(sim.sim, server, steps, *flags))
        try:
            await until(lambda: any(c.desk for c in listener.connections))
            (connection,) = listener.connections
            await asyncio.sleep(1)  # Its offer comes after the hello.
            desk = connection.desk
            assert desk is not None
            able = desk.can(AUDIO_GET.name) and desk.can(AUDIO_SET.name)
            if able:  # Not 1.0.0-alpha.6 and older.
                if not follows:
                    await tune(desk)
                now = await tune_in_a_turn(desk)
                tuned = await desk.tune(now.revision, ("hold", 1000))
                # Already in the next turn of the same conversation, if there is one.
                assert isinstance(tuned, Tuned) and tuned.waits == follows
            run = await talking
        finally:
            talking.cancel()
        assert listener.failures == 0
    run.check(turns_completed=1, transcripts=1 + follows)
    if able:
        assert (run.report["speech_gain"], run.report["hold"]) == (100, 1000)
