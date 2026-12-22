"""Run the published reconnect vectors through the composed server, exactly as on disk."""

import json
from asyncio import Event
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import pytest

from mikrobi.adapters.v1.control import parse_control
from mikrobi.adapters.v1.hello.negotiation import Server
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import settle
from tests.sv_022.rig import Link, Rig, text, turns

VECTORS = Path("contracts/v1/vectors")
CASES = [
    case
    for name in ("hello", "endings")
    for case in json.loads((VECTORS / f"{name}.json").read_bytes())["vectors"]
    if case["direction"] == "D->S"
    and (case["topic"] == "resume" or case["id"] == "queued-cancel-at-session-end")
]


class Replay:
    """The smallest v1 adapter that these messages need. It calls only public ports."""

    def __init__(self, rig: Rig, stack: AsyncExitStack[Any], server: dict[str, Any]) -> None:
        self.rig, self.stack = rig, stack
        self.server = Server(frozenset(server["caps"]) | {"jobs"}, server["minor"])
        self.opened = False
        self.end = ""
        self.due = Event()

    async def connect(self) -> Link:
        self.link = await self.stack.enter_async_context(
            self.rig.link("robot-a", server=self.server)
        )
        self.opened, self.seen = False, 0
        return self.link

    async def reconnect(self) -> dict[str, Any]:
        old, was_over = self.link, bool(self.link.transport.closed)
        await self.connect()
        if was_over:
            return {"result": "accept"}
        assert old.transport.closed == [1008] and not old.peer.check()
        return {"result": "close", "code": "policy", "close": 1008}

    def sent(self) -> list[dict[str, Any]]:
        """New frames as the vectors write them, without the envelope."""
        fresh, self.seen = self.link.transport.sent[self.seen :], len(self.link.transport.sent)
        found = [json.loads(frame) for frame in fresh]
        return [{k: v for k, v in m.items() if k not in ("v", "sid")} for m in found]

    def refused(self) -> dict[str, Any]:
        (error,) = self.link.errors
        return {
            "result": "close",
            "code": json.loads(error)["code"],
            "close": self.link.transport.closed[0],
        }

    async def hello(self, raw: str) -> dict[str, Any]:
        # The published board is t25s. The synthetic principal of this rig is a sim.
        raw = json.dumps(json.loads(raw) | {"board": "sim"})
        if await self.link.greet(raw) is None:
            return self.refused()
        self.opened = True
        (ack,) = self.sent()
        selected = {k: v for k, v in ack.items() if k not in ("type", "utc_ms")}
        return {
            "result": "accept",
            "restored_turns": turns(self.link.owner.context),
            "selected": selected,
        }

    async def device(self, raw: str) -> dict[str, Any]:
        message = parse_control(raw)
        kind = message["type"]
        if not self.opened:
            if kind == "hello":
                return await self.hello(raw)
            assert self.link.peer.receive(raw) is None
            return self.refused()
        session, owner = self.link.session, self.link.owner
        if kind == "error" and message["fatal"]:
            session.close()
            return {"result": "accept"}
        assert message["sid"] == self.link.sid
        owner.confirm()
        if kind == "health":
            assert owner.health(message["uptime_ms"], message["counters"])
        elif kind == "wake_event":
            self.fence = session.start(1, self.work, self.link.control("cancel", 1))
            assert owner.remember(1, text(1))
            self.sent()
        else:
            assert kind == "cancel"
            assert session.peer_cancel(self.fence, self.link.control("cancelled", 1))
            await settle()
            return {"result": "accept", "replies": self.sent()}
        return {"result": "accept"}

    async def work(self, fence: Fence) -> str:
        await self.due.wait()
        return self.end

    async def own(self, raw: str) -> dict[str, Any]:
        if json.loads(raw)["type"] == "cancel":
            assert self.link.session.cancel(self.fence, raw)
        else:
            self.end = raw
            self.due.set()
        await settle()
        return {"result": "sent" if self.sent() else "queued"}


async def prepare(rig: Rig, sid: str, record: dict[str, Any]) -> None:
    """Live through the stored session under the binding that it had, then age it."""
    scope = record["scope"]
    if scope["principal"] == "robot-a":
        rig.assign("device-a", "robot-a", scope["household"], enabled=scope["device"] == "device-a")
        if scope["device"] != "device-a":
            rig.assign("device-b", "nobody", "home-b")
            rig.assign("device-c", "robot-a", scope["household"])
    rig.sids = (name for name in (sid, *(f"s{n}" for n in range(1, 9))))
    async with rig.session(principal=scope["principal"]) as link:
        for number in range(1, record["last_retired_turn"] + 1):
            await link.turn(number)
    assert rig.owners.stored == 1
    rig.assign("device-c", "nobody", "home-a", enabled=False)
    rig.assign("device-a", "robot-a", "home-a")
    await rig.clock.advance(record["age_ms"] * 1000)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
async def test_reconnect_vectors(case: dict[str, Any]) -> None:
    rig = Rig()
    given = case["preconditions"]
    for sid, record in given.get("records", {}).items():
        await prepare(rig, sid, record)
    async with AsyncExitStack[Any]() as stack:
        replay = Replay(rig, stack, given["server"])
        await replay.connect()
        for index, (step, expected) in enumerate(zip(case["input"], case["expected"], strict=True)):
            if step.get("event") == "reconnect":
                result = await replay.reconnect()
            elif "event" in step:
                blocked = step["event"] == "block"
                (
                    replay.link.transport.ready.clear
                    if blocked
                    else replay.link.transport.ready.set
                )()
                await settle()
                result = {"result": "committed", "messages": replay.sent()}
            elif step["from"] == "D":
                result = await replay.device(step["text"])
            else:
                result = await replay.own(step["text"])
            assert result == expected, (index, result, expected)


def test_all_resume_vectors_are_here() -> None:
    ids = {case["id"] for case in CASES}
    assert {"resume-at-limit", "resume-expired", "resume-offer-after-restart"} <= ids
    assert len(CASES) == 28
