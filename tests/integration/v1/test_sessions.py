"""Replacement, tools and what one connection keeps from another."""

import pytest

from mikrobi.identity.principals import Board
from mikrobi.tools.registry.types import Code, Peer, Result, Ticket
from tests.integration.v1.rig import SECOND, Tls, lab
from tests.integration.v1.test_turns import check_reply

pytestmark = pytest.mark.asyncio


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


async def test_a_state_read_and_no_other_tool(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SV-023. Whatever the device offers, only `status` and `volume` exist here."""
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
            ("camera.capture", "{}"),
            ("bag.play", "{}"),
        ):
            assert desk.ask(name, args, 5_000) == Result(Code.DENIED)
        for args, ttl in (('{"x":1}', 5_000), ("{}", 30_001), ("{}", 0)):
            assert desk.ask("status", args, ttl) == Result(Code.INVALID)
        await room.rest()
        assert robot.flow.count("call") == 2


@pytest.mark.parametrize("offset", [0, 1, 999])
@pytest.mark.parametrize(("late_us", "code"), [(0, Code.OK), (2_000, Code.FAILED)])
async def test_the_window_of_a_call_is_whole(
    offset: int, late_us: int, code: Code, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry counts whole milliseconds. Its peer gets every microsecond of the ttl."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        await room.run(1_000 - room.clock.now % 1_000 + offset)
        tell, asked = robot.tell, room.clock.now
        monkeypatch.setattr(robot, "tell", lambda *_, **__: None)  # Not yet.
        tell("capabilities", revision=1, tools=["status"])
        await room.rest()
        call = robot.last("call")
        await room.run(asked + call["ttl_ms"] * 1_000 + late_us - room.clock.now)
        tell("result", id=call["id"], status="ok", data={"level": 40})
        await room.rest()
        desk = room.served(robot).desk
        assert desk is not None
        desk.ask("status", "{}", 5_000)
        assert desk.status is not None and desk.status.status is code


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

        registry = room.listener.shared.reads.registries[Board.SIM]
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
