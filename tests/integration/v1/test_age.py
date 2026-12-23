"""SV-069. A reconnect neither revives nor renews a conversation.

Its age runs from the last voice or the end of the last reply, across every reconnect.
"""

import pytest

from addon.v1.providers import ANSWER, QUESTION
from mikrobi.dialogue.prompt import Prompt
from tests.integration.v1.rig import MS, SECOND, Lab, Tls, lab
from tests.integration.v1.robot import PING, Robot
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


@pytest.mark.parametrize("spoken", [True, False])
@pytest.mark.parametrize(("times", "kept"), [(2, True), (3, False)])
async def test_reconnects_in_a_row_renew_nothing(
    times: int, kept: bool, spoken: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each session ends without a turn, so it hands on the age that it was given.

    Without a message of the robot the older records are not spent either.
    """
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        for _ in range(times):
            await lose(room, robot, 40 * SECOND)
            if spoken:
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
    long = scripted(prompts, reply=[(ANSWER + " ") * 14])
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


async def test_a_filler_that_is_cut_counts_up_to_the_cut(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    slow = scripted(prompts, reply=(9 * SECOND, ANSWER))
    async with lab(loopback_tls, monkeypatch, providers=slow) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        robot.log.clear()
        await room.ask(robot, "manual")
        asked = room.clock.now
        await room.run(3_500 * MS)
        assert robot.last("media_begin")["role"] == "filler" and "media_end" not in robot.flow
        await lose(room, robot, 50 * SECOND)
        await room.run(asked + 121 * SECOND - room.clock.now)
        await turn(room, robot)
        assert QUESTION in prompts[2].context


@pytest.mark.parametrize("ending", ["cut", "cancel"])
async def test_a_greeting_that_nobody_heard_renews_nothing(
    ending: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        await room.run(119 * SECOND)
        robot.plays = False
        robot.wake()
        await room.run(200 * MS)
        live = robot.device.streams["down"]
        assert live is not None and live.packets
        position = {"accepted": live.packets, "played": 0, "queued_ms": live.packets * 20}
        ids = {"turn": robot.device.turn.id, "stream": live.id}
        robot.tell("playout", **ids, **position, underruns=0, drained=False)
        await room.rest()
        if ending == "cancel":
            robot.act("cancel", reason="button")
            await room.rest()
            assert robot.flow[-1] == "cancelled"
        robot.plays = True
        await lose(room, robot, 2 * SECOND)
        await turn(room, robot)
        assert prompts[1].context == ""


@pytest.mark.parametrize(("away", "kept"), [(45, True), (54, False)])
async def test_a_lost_acknowledgement_renews_nothing(
    away: int, kept: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The robot offers the first session again while the server holds the second one open."""
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        await room.run(67 * SECOND)
        offered = robot.sid, robot.device.turn.id
        robot.cut()
        await room.until(lambda: not room.listener.connections)
        assert await robot.dial() == 101
        deliver = robot.socket.on_frame
        robot.socket.on_frame = lambda op, payload: deliver(op, payload) if op == PING else None
        robot.hello(resume=True)
        await room.until(lambda: room.served(robot).session is not None)
        lost, silent = robot.socket, room.served(robot).session
        assert silent is not None
        await room.run(away * SECOND)
        assert robot.device.state == "negotiating" and silent.check(), "still open"
        robot.act("disconnect")
        assert await room.connect(robot, resume=True) == "context"
        offer = robot.device.offer["resume"]
        assert (offer["sid"], offer["turn"]) == offered
        await room.until(lost.lost.is_set)
        assert not silent.check() and len(room.listener.connections) == 1
        await turn(room, robot)
        assert (QUESTION in prompts[1].context) is kept
