"""Our own faults and the ends that a robot does not choose. Each costs one connection."""

import json
from typing import Any

import pytest

from addon.v1.connection import Connection
from addon.v1.link import Link
from mikrobi.adapters.v1.hello.admission import Handshake
from mikrobi.sessions.resume.ownership import Owner, Owners
from tests.integration.v1.rig import SECOND, Tls, lab
from tests.integration.v1.robot import CLOSE, TEXT, frame
from tests.integration.v1.test_turns import check_reply

pytestmark = pytest.mark.asyncio


async def test_a_crash_costs_one_connection_and_quotes_nothing(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    async with lab(loopback_tls, monkeypatch, healthy=False) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(other)
        await room.connect(robot)
        adapter = room.served(robot).adapter
        assert adapter is not None

        async def broken(*_: Any, **__: Any) -> None:
            raise RuntimeError(robot.secret)

        monkeypatch.setattr(adapter, "receive", broken)
        robot.wake()
        await room.until(robot.socket.lost.is_set)
        assert robot.closed == 1011 and room.listener.failures == 1
        assert '"connection_failed"' in (out := "".join(capfd.readouterr()))
        assert robot.secret not in out
        assert await room.connect(robot) == "fresh"
        await room.ask(other, "manual")
        await room.finish(other)
        check_reply(other)


async def test_a_crash_before_the_session_also_has_its_code(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(*_: Any) -> None:
        raise RuntimeError

    async with lab(loopback_tls, monkeypatch, healthy=False) as room:
        monkeypatch.setattr(Connection, "_acknowledge", broken)
        robot = room.robot()
        assert await robot.dial() == 101
        robot.hello()
        await room.until(robot.socket.lost.is_set)
        assert robot.closed == 1011 and room.listener.failures == 1
        assert not caplog.records, "aiohttp answered or logged it"


async def test_a_broken_upgrade_leaves_no_owner_behind(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch, healthy=False) as room:
        robot, again = room.robot(), room.robot()
        await room.connect(robot)

        def broken(link: object, response: bytes) -> None:
            raise RuntimeError

        with monkeypatch.context() as patch:
            patch.setattr(Link, "start", broken)
            assert await again.dial() == 0
        assert not again.socket.raw, "a frame without a 101"
        await room.rest()
        # The newer admission had already replaced the older one.
        assert robot.closed == 1008 and room.listener.failures == 1
        assert not room.listener.connections
        assert await room.connect(robot) == "fresh"


async def test_a_request_during_the_shutdown_is_refused(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        await room.listener.stop()
        assert await room.robot().dial() == 503
        assert not room.listener.connections


async def test_an_admission_that_ends_with_the_101(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim = Owners.claim

    def late(owners: Owners, peer: Handshake) -> Owner | None:
        room.listener.directory.revoke(room.house.robots[0].principal)
        return claim(owners, peer)

    async with lab(loopback_tls, monkeypatch) as room:
        monkeypatch.setattr(Owners, "claim", late)
        robot = room.robot()
        assert await robot.dial() == 101
        await room.until(robot.socket.lost.is_set)
        assert robot.closed == 1008 and not robot.log


async def test_nothing_may_follow_the_hello_before_its_answer(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        assert await robot.dial() == 101
        hello = json.dumps({"type": "hello", "v": 1, "build": "b"} | robot.device.offer)
        robot.socket.write(frame(TEXT, hello.encode()) + frame(TEXT, hello.encode()))
        await room.until(robot.socket.lost.is_set)
        assert robot.closed == 1002 and robot.log[-1]["code"] == "invalid_control"


@pytest.mark.parametrize("hangs_up", [False, True])
async def test_a_robot_that_does_not_take_its_answer_is_still_heard(
    hangs_up: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The acknowledgement waits for the line. What comes meanwhile is judged at once."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        assert await robot.dial() == 101
        room.link(robot).pause_writing()
        robot.hello()
        await room.rest()
        assert robot.log == [] and room.listener.connections
        if hangs_up:
            robot.socket.write(frame(CLOSE, (1000).to_bytes(2)))
        else:
            robot.write("{}")
        await room.rest()
        assert not room.listener.connections and robot.socket.lost.is_set()


async def test_the_robot_says_goodbye(loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.tell("goodbye", reason="sleep")
        await room.until(robot.socket.lost.is_set)
        assert robot.closed == 1000 and not room.listener.connections


async def test_a_shutdown_in_every_state(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch, households=3) as room:
        waiting, hearing, speaking = room.robot(0), room.robot(1), room.robot(2)
        assert await waiting.dial() == 101
        await room.connect(hearing)
        await room.connect(speaking)
        hearing.listen("manual")
        await room.say(hearing)
        speaking.wake()
        await room.until(lambda: "media_begin" in speaking.flow)
    assert [robot.closed for robot in room.robots] == [1000] * 3
    assert waiting.flow == [] and hearing.flow[-1] == speaking.flow[-1] == "goodbye"
    assert room.clock.now < 2 * SECOND
