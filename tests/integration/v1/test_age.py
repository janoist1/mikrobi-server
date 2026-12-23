"""SV-069. A reconnect neither revives nor renews a conversation.

Its age runs from the last voice or the end of the last reply, across every reconnect.
"""

import pytest

from addon.v1.providers import ANSWER, QUESTION
from mikrobi.dialogue.prompt import Prompt
from tests.integration.v1.rig import SECOND, Lab, Tls, lab
from tests.integration.v1.robot import Robot
from tests.integration.v1.test_talk import again, scripted, turn

pytestmark = pytest.mark.asyncio


async def lose(room: Lab, robot: Robot, away: int) -> None:
    """The socket is cut, and the robot comes back after this time."""
    robot.cut()
    await room.until(lambda: not room.listener.connections)
    await room.run(away)
    assert await room.connect(robot, resume=True) == "context"


@pytest.mark.parametrize(("idle", "away"), [(600, 0), (120, 0), (70, 55)])
async def test_a_conversation_that_is_over_does_not_come_back(
    idle: int, away: int, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        await room.run(idle * SECOND)
        await lose(room, robot, away * SECOND)
        await turn(room, robot)
        assert [prompt.context for prompt in prompts] == ["", ""]
        # The new conversation is as resumable as any other.
        await again(room, robot)
        await turn(room, robot)
        assert QUESTION in prompts[2].context


@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize(("times", "kept"), [(2, True), (3, False)])
async def test_reconnects_in_a_row_renew_nothing(
    times: int, kept: bool, confirmed: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each session ends without a turn, so it hands on the age that it was given."""
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        for _ in range(times):
            await lose(room, robot, 40 * SECOND)
            if confirmed:
                robot.tell("health", uptime_ms=1, counters={})
            await room.run(5 * SECOND)
        await turn(room, robot)
        assert (QUESTION in prompts[1].context) is kept


@pytest.mark.parametrize("idle", [100, 121])
async def test_a_voice_in_a_turn_that_is_cut_counts_for_its_own_conversation(
    idle: int, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A voice in time keeps the conversation. One that comes too late begins another."""
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        await room.run(idle * SECOND)
        robot.listen("manual")
        await room.say(robot)
        await lose(room, robot, 50 * SECOND)
        await turn(room, robot)
        assert (QUESTION in prompts[1].context) is (idle == 100)


async def test_a_reply_that_is_cut_counts_up_to_the_cut(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    long = scripted(prompts, reply=(ANSWER + " ") * 14)
    async with lab(loopback_tls, monkeypatch, providers=long) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        robot.log.clear()
        await room.ask(robot, "manual")
        asked = room.clock.now
        await room.run(12 * SECOND)
        assert robot.flow[-1] == "cue", "the reply still plays"
        await lose(room, robot, 50 * SECOND)
        await room.run(asked + 121 * SECOND - room.clock.now)
        await turn(room, robot)
        assert QUESTION in prompts[2].context
