"""Who gets no session, and that nobody else notices."""

import asyncio
from contextlib import suppress
from typing import Any

import pytest

from tests.harness.transport import encode
from tests.integration.v1.rig import MS, SECOND, Lab, Tls, lab
from tests.integration.v1.robot import Robot, frame

pytestmark = pytest.mark.asyncio

LINE = "GET {} HTTP/1.1"
REQUESTS: list[tuple[int, dict[str, Any]]] = [
    (404, {"line": LINE.format("/")}),
    (404, {"line": LINE.format("/mikrobi/v1")}),
    (404, {"line": LINE.format("/mikrobi/v1/demo/")}),
    (404, {"line": LINE.format("/xiaozhi/v1/")}),
    (404, {"line": "POST /mikrobi/v1/ HTTP/1.1"}),
    (404, {"Host": "127.0.0.1"}),
    (404, {"Host": "mikrobi.example"}),
    (400, {"line": LINE.format("/mikrobi/v1/?device=h1d1")}),
    (426, {"Upgrade": None}),
    (426, {"Upgrade": "h2c"}),
    (426, {"Sec_WebSocket_Protocol": None}),
    (426, {"Sec_WebSocket_Protocol": "mikrobi.v2"}),
    (426, {"Sec_WebSocket_Protocol": "xiaozhi"}),
    (426, {"Sec_WebSocket_Extensions": "permessage-deflate"}),
    (401, {"Authorization": None}),
    (401, {"Authorization": "Bearer forged"}),
    (401, {"Authorization": "Basic aDFkMTp4"}),
    (400, {"Sec_WebSocket_Version": "8"}),
    (400, {"Sec_WebSocket_Version": None}),
    (400, {"Sec_WebSocket_Key": None}),
    (400, {"Sec_WebSocket_Key": "c2hvcnQ="}),
    (400, {"Sec_WebSocket_Key": "no base64 at all"}),
    (400, {"Connection": "keep-alive"}),
    (400, {"Content_Length": "5"}),
]


async def check_undisturbed(room: Lab, robot: Robot) -> None:
    """The session of the real robot still talks."""
    robot.log.clear()
    await room.ask(robot, "manual")
    await room.finish(robot)
    assert robot.last("turn_end")["outcome"] == "ok"


async def test_a_refused_request_costs_nothing(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also a thief of the credential that gets the rest wrong does not push out the owner."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        access = room.listener.shared.access
        before = access.inspect_usage()
        spent = room.listener.directory.inspect_device_usage("h1d1")
        for status, changes in REQUESTS:
            other = room.robot()
            assert await other.dial(**changes) == status, changes
            assert "Upgrade: websocket" in other.socket.head or status != 426
            await other.socket.lost.wait()  # One request per connection.
            assert access.inspect_usage() == before
        assert room.listener.directory.inspect_device_usage("h1d1") == spent
        await check_undisturbed(room, robot)


async def test_a_plain_connection_gets_no_answer(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        reader, writer = await asyncio.open_connection("127.0.0.1", room.listener.port)
        writer.write(room.robot().request())
        with pytest.raises((ConnectionError, asyncio.IncompleteReadError)):
            answer = await reader.readexactly(12)
            raise AssertionError(answer)
        writer.close()
        with suppress(ConnectionError):
            await writer.wait_closed()


async def test_a_revoked_or_unknown_identity(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADM-6. The open session ends with 1008 in the same step, and the secret is dead."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.connect(other)
        room.listener.directory.revoke(room.house.robots[0].principal)
        room.listener.changed()
        await room.rest()
        assert robot.closed == 1008 and robot.log[-1]["code"] == "policy"
        assert await robot.dial() == 401
        await check_undisturbed(room, other)


async def test_a_fifth_robot_waits(loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch) -> None:
    async with lab(loopback_tls, monkeypatch, households=5) as room:
        for index in range(4):
            await room.connect(room.robot(index))
        fifth = room.robot(4)
        assert await fifth.dial() == 503
        assert "Retry-After: 5" in fifth.socket.head
        assert room.listener.directory.inspect_device_usage("h5d1").used == 0
        room.robots[1].cut()
        await room.until(lambda: len(room.listener.connections) == 3)
        assert await room.connect(fifth) == "fresh"


HELLO = dict(type="hello", v=1, board="sim", minor=0, build="b", max_payload=512)
HELLO |= dict(up=[20], down=[20], caps=["half_duplex", "cancel", "playout"])
FIRST: list[tuple[int, str, Any]] = [
    (1002, "unsupported_profile", HELLO | {"v": 2}),
    (1002, "unsupported_profile", HELLO | {"caps": ["half_duplex", "cancel"]}),
    (1002, "unsupported_profile", HELLO | {"up": [40]}),
    (1002, "unsupported_profile", HELLO | {"max_payload": 300}),
    (1008, "policy", HELLO | {"board": "t25s"}),
    (1002, "invalid_control", {"type": "hello", "transport": "websocket", "version": 1}),
    (1002, "invalid_control", {"type": "wake_event", "v": 1, "turn": 1}),
    (1002, "invalid_control", b"\1" + bytes(20)),
    (1007, "invalid_control", None),
]


@pytest.mark.parametrize(("close", "code", "first"), FIRST, ids=range(len(FIRST)))
async def test_an_unsupported_client_is_told_why(
    close: int, code: str, first: Any, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        assert await robot.dial() == 101
        if first is None:
            robot.socket.write(frame(1, b'{"type":"\xff"}'))
        else:
            robot.write(first if isinstance(first, bytes) else encode(first, ""))
        await room.rest()
        (error,) = robot.log
        assert error == {"type": "error", "v": 1, "code": code, "fatal": True}
        assert robot.closed == close and robot.socket.lost.is_set()


async def test_a_silent_client_has_five_seconds(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        assert await robot.dial() == 101
        await room.run(5 * SECOND - 1)
        assert robot.closed is None
        await room.run(1)
        assert robot.closed == 1002


async def test_stale_and_foreign_resume(loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch) -> None:
    """RES-2. Another household's name, a turn that never ended and a late return look the same."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot, thief = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.ask(robot, "manual")
        await room.finish(robot)
        sid = robot.sid
        robot.cut()
        await room.until(lambda: not room.listener.connections)
        thief.device.previous = (sid, 1)
        assert await room.connect(thief, resume=True) == "expired"
        robot.device.previous = (sid, 2)
        assert await room.connect(robot, resume=True) == "expired"
        robot.cut()
        await room.until(lambda: len(room.listener.connections) == 1)
        await room.run(60 * SECOND + MS)
        robot.device.previous = (sid, 1)
        assert await room.connect(robot, resume=True) == "expired"
        await check_undisturbed(room, robot)
