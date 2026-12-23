"""What a conversation keeps, what ends it, and the budget of the process."""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager

import pytest

from addon.speech.doubles import Step, offline
from addon.speech.trial import Trial
from addon.v1.providers import ANSWER, QUESTION, Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Clock
from tests.integration.v1.rig import SECOND, SPOKEN_MS, Lab, Tls, lab
from tests.integration.v1.robot import Robot
from tests.integration.v1.test_turns import check_reply

pytestmark = pytest.mark.asyncio
BYE = "Szia!"


def scripted(prompts: list[Prompt], *said: str, reply: Iterable[Step] = (ANSWER,)) -> Open:
    """The robot hears `said` in this order, and QUESTION from then on."""
    texts = iter(said)

    def heard() -> Script:
        return Script((Event(Kind.FINAL, next(texts, QUESTION), 1),))

    def answer(prompt: Prompt) -> Iterable[Step]:
        prompts.append(prompt)
        return reply

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        yield Chosen(offline(clock, heard, answer), None)

    return opened


async def turn(room: Lab, robot: Robot) -> str:
    """One question with its whole reply. What the robot does next."""
    await room.ask(robot, "manual")
    await room.finish(robot)
    return str(robot.last("turn_end")["next"])


async def again(room: Lab, robot: Robot) -> str:
    """Lose the socket and come back."""
    old = room.served(robot)
    robot.cut()
    await room.until(lambda: old not in room.listener.connections)
    return await room.connect(robot, resume=True)


async def test_a_reconnect_goes_on_with_what_was_really_heard(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await room.ask(robot, "manual")
        await room.finish(robot)
        # The second turn is cut while its first sentence plays, so it never ended.
        await room.ask(robot, "manual")
        await room.until(lambda: "media_begin" in robot.flow[-3:])
        old = robot.sid
        robot.cut()
        await room.until(lambda: not room.listener.connections)
        await room.run(59 * SECOND)
        assert await room.connect(robot, resume=True) == "context"
        assert robot.sid != old and robot.device.turn.id == 0
        await room.ask(robot, "manual")
        await room.finish(robot)
        check_reply(robot)
        assert prompts[0].context == ""
        assert prompts[2].context == prompts[1].context
        assert QUESTION in prompts[2].context and "világít" in prompts[2].context


async def test_a_resumed_conversation_ends_by_itself(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        assert await again(room, robot) == "context"
        await room.run(121 * SECOND)
        await turn(room, robot)
        assert [prompt.context for prompt in prompts] == ["", ""]


async def test_records_do_not_pile_up(loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.cut()
        await room.until(lambda: not room.listener.connections)
        assert room.listener.shared.owners.stored == 1
        await room.run(61 * SECOND)
        assert room.listener.shared.owners.stored == 0


@pytest.mark.parametrize("drained", [True, False])
async def test_the_confirmed_end_of_a_farewell_ends_the_conversation(
    drained: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The robot cancels in one breath with its last report, so nothing but that report tells."""
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts, QUESTION, BYE)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        robot.log.clear()
        await room.ask(robot, "manual")
        render = robot.render
        pressed: list[int] = []

        def rendered(*, report: bool) -> None:
            stream = robot.device.streams["down"]
            render(report=report)
            over = stream is not None and robot.device.streams["down"] is None
            if not pressed and (over if drained else stream is not None and stream.played):
                pressed.append(room.clock.now)
                robot.act("cancel", reason="button")

        monkeypatch.setattr(robot, "render", rendered)
        await room.until(lambda: robot.flow[-1:] == ["cancelled"])
        assert robot.last("transcript")["text"] == BYE and "turn_end" not in robot.flow
        await turn(room, robot)
        assert len(prompts) == 2
        assert (QUESTION in prompts[1].context) is not drained


async def test_a_farewell_is_not_resumed(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts, QUESTION, BYE)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        assert await turn(room, robot) == "sleep"
        await again(room, robot)
        await turn(room, robot)
        assert [prompt.context for prompt in prompts] == ["", ""]


GENEROUS = {
    "turns": 100,
    "length_us": 3_600 * SECOND,
    "recognized_us": 3_600 * SECOND,
    "synthesized_chars": 100_000,
}


def costly(trials: list[Trial], prompts: list[Prompt], **limits: int) -> Open:
    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        trials.append(Trial(clock, **GENEROUS | limits))
        async with scripted(prompts)(clock) as free:
            yield Chosen(free.providers, trials[0])

    return opened


async def refused(room: Lab, robot: Robot) -> None:
    robot.log.clear()
    await room.until(lambda: robot.flow[-1:] == ["cancel"])
    await room.rest()
    assert robot.flow == ["cancel"] and robot.last("cancel")["reason"] == "timeout"
    assert robot.device.state == "open"


async def test_all_robots_share_the_one_trial(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    trials: list[Trial] = []
    prompts: list[Prompt] = []
    providers = costly(trials, prompts, turns=3)
    async with lab(loopback_tls, monkeypatch, providers=providers) as room:
        first, second = room.robot(0), room.robot(1)
        await room.connect(first)
        await room.connect(second)
        await turn(room, first)
        check_reply(first)
        assert trials[0].recognized_us_left == GENEROUS["recognized_us"] - SPOKEN_MS * 1_000
        spoken = GENEROUS["synthesized_chars"] - trials[0].synthesized_chars_left
        assert spoken >= len(ANSWER.replace(" ", ""))
        await turn(room, second)
        await again(room, first)
        first.wake()
        await room.finish(first)
        assert len(trials) == 1 and trials[0].over and len(prompts) == 2
        left = trials[0].recognized_us_left, trials[0].synthesized_chars_left
        for robot in (first, second):
            robot.wake()
            await refused(room, robot)
            robot.listen("manual")
            await refused(room, robot)
        assert left == (trials[0].recognized_us_left, trials[0].synthesized_chars_left)
        assert trials[0].turns_left == 0 and len(prompts) == 2


@pytest.mark.parametrize("limit", ["recognized_us", "synthesized_chars"])
async def test_a_running_turn_never_exceeds_the_trial(
    limit: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    trials: list[Trial] = []
    prompts: list[Prompt] = []
    providers = costly(trials, prompts, **{limit: 10})
    async with lab(loopback_tls, monkeypatch, providers=providers) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.listen("manual")
        await room.say(robot)
        if robot.device.streams["up"] is not None:
            robot.stop()
        await room.until(lambda: robot.flow[-1:] == ["cancel"])
        assert trials[0].over and "media_begin" not in robot.flow
        assert len(prompts) == (limit == "synthesized_chars")
