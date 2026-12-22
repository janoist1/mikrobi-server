"""Reconnect, replacement, tools and what one connection keeps from another."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from addon.speech.doubles import offline
from addon.speech.path import Providers
from addon.v1.providers import ANSWER, QUESTION, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Clock
from mikrobi.tools.registry.types import Code, Peer, Result, Ticket
from tests.integration.v1.rig import SECOND, Tls, lab
from tests.integration.v1.test_turns import check_reply

pytestmark = pytest.mark.asyncio


def recording(prompts: list[Prompt]) -> Open:
    def answer(prompt: Prompt) -> tuple[str]:
        prompts.append(prompt)
        return (ANSWER,)

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Providers]:
        yield offline(clock, lambda: Script((Event(Kind.FINAL, QUESTION, 1),)), answer)

    return opened


async def test_a_reconnect_goes_on_with_what_was_really_heard(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=recording(prompts)) as room:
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


async def test_a_second_connection_replaces_the_first(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.listen("manual")
        await room.say(robot)
        first, again = robot.socket, room.robot()
        old = room.served(robot).session
        assert old is not None
        assert await room.connect(again) == "fresh"
        await room.rest()
        assert robot.closed == 1008 and first.lost.is_set() and not old.check()
        assert len(room.listener.connections) == 1
        await room.ask(again, "manual")
        await room.finish(again)
        check_reply(again)


async def test_every_connection_has_its_own_zero(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The markers of a turn count from its own connection, whatever ran before."""
    records = []
    async with lab(loopback_tls, monkeypatch) as room:
        for index in (0, 1, 0):
            robot = room.robot(index)
            await room.connect(robot)
            await room.ask(robot, "manual")
            await room.finish(robot)
            session = room.served(robot).session
            assert session is not None
            records.append(dict(session.trace.markers))
            robot.cut()
            await room.run(7 * SECOND)
    assert records[0] == records[1] == records[2]


async def test_a_state_read_and_no_effect(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SV-023. Whatever the device offers, only `status` exists here."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.tell("capabilities", revision=1, tools=["status", "volume", "camera.capture"])
        await room.rest()
        desk = room.served(robot).desk
        assert desk is not None and robot.flow == ["hello_ack", "call"]
        call = robot.last("call")
        assert (call["name"], call["args"], call["ttl_ms"]) == ("status", {}, 5_000)
        # The answer is fetched with the next question, which goes out under a new ID.
        ticket = desk.ask("status", "{}", 30_000)
        assert isinstance(ticket, Ticket) and desk.status == Result(Code.OK, '{"level":40}')
        await room.rest()
        assert robot.last("call")["ttl_ms"] == 30_000
        for name, args in (
            ("volume", '{"level":10}'),
            ("camera.capture", "{}"),
            ("bag.play", "{}"),
        ):
            assert desk.ask(name, args, 5_000) == Result(Code.DENIED)
        for args, ttl in (('{"x":1}', 5_000), ("{}", 30_001), ("{}", 0)):
            assert desk.ask("status", args, ttl) == Result(Code.INVALID)
        await room.rest()
        assert robot.flow.count("call") == 2


@pytest.mark.parametrize(
    "result",
    [
        {"id": "x", "status": "done"},
        {"id": "x", "status": "ok", "data": []},
        {"id": "", "status": "ok"},
        {"id": "x", "status": "ok", "turn": 9},
    ],
)
async def test_only_checked_answers_reach_the_registry(
    result: dict[str, object], loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        seen: list[str] = []

        def complete(peer: Peer, raw: str) -> bool:
            seen.append(raw)
            return False

        registry = room.listener.shared.reads.registry
        monkeypatch.setattr(registry, "complete", complete)
        robot = room.robot()
        await room.connect(robot)
        # The registry needs the text as it came: spaces, order and duplicates.
        text = f'{{"v":1, "type":"result","sid":"{robot.sid}","id":"a","status":"ok" }}'
        robot.write(text)
        await room.rest()
        assert seen == [text]
        robot.tell("result", **result)
        await room.until(robot.socket.lost.is_set)
        assert seen == [text] and robot.closed == 1002


async def test_one_robots_answer_settles_no_other_call(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robots = [room.robot(0), room.robot(1)]
        for robot in robots:
            await room.connect(robot)
        monkeypatch.setattr(robots[0], "tell", lambda *_, **__: None)  # It never answers.
        type(robots[0]).tell(robots[0], "capabilities", revision=1, tools=["status"])
        await room.rest()
        call = robots[0].last("call")
        robots[1].tell("result", id=call["id"], status="ok", data={"level": 99})
        await room.run(6 * SECOND)
        desk = room.served(robots[0]).desk
        assert desk is not None
        desk.ask("status", "{}", 5_000)
        assert desk.status is not None and desk.status.status is Code.FAILED
