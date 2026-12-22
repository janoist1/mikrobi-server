"""Who gets no session: other versions, other routes, other identities, other people's memory."""

import asyncio
import json
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.integration.interop.disturb import Once, fields, text
from tests.integration.interop.firmware import ROOT, Build
from tests.integration.interop.relay import LEAVE_S, Call, Frames, Plan, relaying
from tests.integration.interop.rig import DENIED, Server, serving, talk
from tests.integration.v1.robot import frame
from tests.pr_005.model import Message

pytestmark = pytest.mark.asyncio

ASK = ("wait online", "talk c3", "wait idle")
VECTORS = json.loads((ROOT / "contracts/v1/vectors/admission.json").read_text())["vectors"]


class Rewritten(Plan):
    """The request of the robot with one difference."""

    def __init__(self, old: bytes, new: bytes) -> None:
        self.old, self.new = old, new

    async def request(self, head: bytes) -> bytes:
        assert head.count(self.old) == 1
        return head.replace(self.old, self.new)


REQUESTS = [
    (426, b"mikrobi.v1\r\n", b"mikrobi.v2\r\n"),
    (404, b"/mikrobi/v1/ ", b"/mikrobi/v2/ "),
    (404, b"/mikrobi/v1/ ", b"/mikrobi/v1/demo/ "),
    (401, b"Bearer ", b"Bearer x"),
]


async def test_a_refused_upgrade_stops_the_robot(sim: Build) -> None:
    async def ask(robot: int, status: int, old: bytes, new: bytes) -> None:
        async with relaying(server, Rewritten(old, new)) as relay:
            run = await talk(sim.sim, relay, ASK, robot=robot)
            assert run.code == DENIED and run.report["sessions"] == 0
            assert [call.status for call in relay.calls] == [status]

    async with serving() as server:
        await asyncio.gather(*(ask(robot, *case) for robot, case in enumerate(REQUESTS)))


HELLOS: list[tuple[int, str, Once]] = [
    (1002, "unsupported_profile", Once("D", "hello", fields(v=2))),
    (1002, "unsupported_profile", Once("D", "hello", fields(up=[40]))),
    (1002, "unsupported_profile", Once("D", "hello", fields(caps=["half_duplex", "cancel"]))),
    (1008, "policy", Once("D", "hello", fields(board="t25s"))),
    (1002, "", Once("S", "hello_ack", fields(v=2))),
    (1002, "", Once("S", "hello_ack", fields(up=40))),
    (1002, "", Once("S", "hello_ack", fields(caps=["half_duplex", "cancel"]))),
    (1002, "", Once("S", "hello_ack", fields(resume_state="context"))),
]


@pytest.mark.parametrize("sender", "DS")
async def test_another_version_or_profile_is_denied(sim: Build, sender: str) -> None:
    async def ask(robot: int, close: int, code: str, plan: Once) -> None:
        async with relaying(server, plan) as relay:
            run = await talk(sim.sim, relay, ASK, robot=robot)
            (call,) = relay.calls
        assert run.code == DENIED and run.report["sessions"] == run.report["uploads"] == 0
        assert call.closes[{"D": "S", "S": "D"}[sender]] == close
        assert [m["code"] for m in call.sent("S", "error")] == ([code] if code else [])

    async with serving() as server:
        cases = [case for case in HELLOS if case[2].sender == sender]
        await asyncio.gather(*(ask(robot, *case) for robot, case in enumerate(cases)))


class SlowClose(Once):
    """The robot has the error and leaves, before we read the close that the server sent after it."""

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        frames = await super().pass_on(call, sender, m, op, payload)
        if m["type"] != "error":
            return frames
        robot = call.ends["S"]
        robot.write(frame(op, payload, masked=False))
        with suppress(ConnectionError):  # It leaves with a reset.
            async with asyncio.timeout(LEAVE_S):
                await robot.wait_closed()
        return []


@asynccontextmanager
async def slow_line(server: Server) -> AsyncIterator[Server]:
    """The records of the server arrive one by one, so its close is still on the way."""

    async def forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(ConnectionError, asyncio.IncompleteReadError):
            while data := await reader.read(4_096):
                writer.write(data)
        writer.close()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        records, up = await asyncio.open_connection("127.0.0.1", server.port)
        sending = asyncio.create_task(forward(reader, up))
        with suppress(ConnectionError, asyncio.IncompleteReadError):
            while True:
                head = await records.readexactly(5)
                body = await records.readexactly(int.from_bytes(head[3:]))
                await asyncio.sleep(0.05)
                writer.write(head + body)
        writer.close()
        await sending

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as line:
        port = line.sockets[0].getsockname()[1]
        yield replace(server, facts=server.facts | {"port": port})


async def test_the_close_after_an_error_is_seen_when_the_robot_left_first(sim: Build) -> None:
    async with serving() as server, slow_line(server) as slow:
        for door, plan in ((server, SlowClose), (slow, Once)):
            async with relaying(door, plan("D", "hello", fields(v=2))) as relay:
                run = await talk(sim.sim, relay, ASK)
            assert run.code == DENIED and relay.calls[0].closes["S"] == 1002


async def test_the_legacy_hello_is_no_session(sim: Build) -> None:
    """The robot itself was not at fault, so its next connection works."""
    legacy = text(b'{"type":"hello","transport":"websocket","version":1}')
    async with serving() as server, relaying(server, Once("D", "hello", legacy)) as relay:
        run = await talk(sim.sim, relay, [*ASK, "quit"], "--no-follow")
        assert relay.calls[0].closes == {"S": 1002} and relay.calls[0].ack == {}
        run.check(turns_completed=1, sessions=1)


async def status_of(server: Server, request: dict[str, Any], secret: str) -> int:
    """The answer to the request of an admission vector. The rest of it is a valid upgrade."""
    tls = ssl.create_default_context(cafile=server.facts["ca"])
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port, ssl=tls)
    lines = [f"{request['method']} {request['path']} HTTP/1.1", f"Host: {server.authority}"]
    lines += ["Connection: Upgrade", "Sec-WebSocket-Version: 13"]
    lines += ["Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA=="]
    lines += [f"{name}: {value}" for name, value in request["headers"].items()]
    writer.write("\r\n".join([*lines, "", ""]).replace("tok-a-new", secret).encode())
    try:
        return int((await reader.readuntil(b"\r\n")).split()[1])
    finally:
        writer.transport.abort()


async def test_the_demo_does_not_reach_the_robots(sim: Build) -> None:
    """The demo vectors against the device listener. SV-042 runs them again on its own origin.

    A real secret takes the place of the synthetic one, so that only the route can refuse it.
    """
    sent = 0
    async with serving() as server:
        secret = (server.root / server.robots[0]).read_text()
        for vector in VECTORS:
            demo = vector["preconditions"]["listener"] == "demo"
            if not demo and "demo" not in vector["id"]:
                continue
            for step, expected in zip(vector["input"], vector["expected"], strict=True):
                status = await status_of(server, step, secret)
                assert status == (404 if demo else expected["http"]), vector["id"]
                sent += 1
        run = await talk(sim.sim, server, [*ASK, "quit"], "--no-follow")
    assert sent >= 12
    run.check(turns_completed=1, sessions=1)


async def test_an_unknown_secret(sim: Build, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("synthetic-and-never-issued")
    async with serving() as server:
        run = await talk(sim.sim, server, ASK, secret=secret)
    assert run.code == DENIED and run.report["sessions"] == 0


class Thief(Plan):
    """Offers the session of somebody else in the second hello, or speaks in it."""

    def __init__(self) -> None:
        self.stolen: dict[str, Any] | None = None
        self.used = False

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        if self.stolen is None or m["type"] != "hello":
            return [(op, payload)]
        self.used = True
        return fields(resume=self.stolen)(call, op, payload)


async def test_resume_stays_in_its_household(sim: Build) -> None:
    """The owner gets its context back. A robot of another household gets `expired`, and nothing
    that tells whether the session exists."""
    back = (*ASK, "drop", "wait offline", "wait online", "sleep 100", "talk c3", "wait idle")
    async with serving() as server, relaying(server) as relay:
        owner = await talk(sim.sim, relay, [*back, "quit"], "--no-follow", robot=0)
        first, second = relay.calls
        assert (first.ack["resume_state"], second.ack["resume_state"]) == ("fresh", "context")
        (offer,) = second.sent("D", "hello")
        assert offer["resume"]["sid"] == first.ack["sid"] != second.ack["sid"]
        assert offer["resume"]["turn"] == 1
        owner.check(turns_completed=2, sessions=2, resumed=1)

        thief = Thief()
        async with relaying(server, thief) as other:
            thief.stolen = offer["resume"] | {"sid": second.ack["sid"]}
            await talk(sim.sim, other, ["wait online", "quit"], robot=1)
            assert thief.used and [c.ack["resume_state"] for c in other.calls] == ["expired"]
        # The session of somebody else in a message is a broken message.
        spoken = Once("D", "listen_open", fields(sid=second.ack["sid"]))
        async with relaying(server, spoken) as other:
            run = await talk(sim.sim, other, [*ASK, "quit"], "--no-follow", robot=1)
            assert other.calls[0].closes == {"S": 1002}
            assert run.report["turns_completed"] == 0 and run.report["turns_broken"] == 1
