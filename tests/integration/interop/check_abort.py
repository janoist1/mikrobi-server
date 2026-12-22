"""Stops: by the user, by both sides at once, and against a side that nobody reads."""

import asyncio
from dataclasses import dataclass, field

import pytest

from tests.integration.interop.disturb import Once, dropped
from tests.integration.interop.firmware import Build
from tests.integration.interop.relay import Call, Frames, Plan, block, flood, relaying, until_cut
from tests.integration.interop.rig import serving, talk
from tests.integration.interop.scripted import SHORT, played
from tests.pr_005.model import Message

pytestmark = pytest.mark.asyncio

SLOW = "tests.integration.interop.scripted:slow"
AGAIN = ("wait idle", "wait online", "sleep 100", "talk c3", "wait idle", "quit")
# The 100 ms of FEN-7, seen by another process. It stays below the 250 ms of an ordinary blocked
# write, so it tells the abort from that.
SEEN_S = 0.2


async def test_five_stops_while_listening_and_while_playing(sim: Build) -> None:
    """After each stop the robot goes on in the same session, and nothing old is heard."""
    steps = ["wait online"]
    for _ in range(2):
        steps += ["talk c31", "sleep 400", "cancel", "wait idle"]
    for _ in range(3):
        steps += ["talk c3", "wait playing", "sleep 200", "cancel", "wait idle"]
    async with serving() as server, relaying(server) as relay:
        run = await talk(sim.sim, relay, [*steps, "quit"], "--no-follow")
        (call,) = relay.calls
        assert [m["turn"] for m in call.sent("D", "cancel")] == [1, 2, 3, 4, 5]
        assert [m["turn"] for m in call.sent("S", "cancelled")] == [1, 2, 3, 4, 5]
        assert call.sent("S", "turn_end") == call.sent("S", "error") == []
    run.check(cancels=5, cancels_settled=5, turns_completed=0, sessions=1, transport_aborts=0)


@dataclass
class Crossed(Once):
    """A lost packet makes the server cancel. That waits until the robot's own cancel is out."""

    crossed: asyncio.Event = field(default_factory=asyncio.Event)

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        if m["type"] == "cancel":
            if sender == "D":
                self.crossed.set()
            else:
                async with asyncio.timeout(2):  # Or the robot never pressed, and the relay fails.
                    await self.crossed.wait()
        return await super().pass_on(call, sender, m, op, payload)


async def test_simultaneous_cancels(sim: Build) -> None:
    """FEN-4: both acknowledge once, and the next turn works in the same session."""
    plan = Crossed("D", "media", dropped, 15)
    steps = ("wait online", "talk c31", "sleep 500", "cancel", "wait idle", "talk c3", "wait idle")
    async with serving() as server, relaying(server, plan) as relay:
        run = await talk(sim.sim, relay, [*steps, "quit"], "--no-follow")
        (call,) = relay.calls
        for side in "DS":
            assert [m["turn"] for m in call.sent(side, "cancel")] == [1]
            assert [m["turn"] for m in call.sent(side, "cancelled")] == [1]
        assert [m["turn"] for m in call.sent("S", "turn_end")] == [2]
    run.check(cancels=1, turns_completed=1, sessions=1, transport_aborts=0)


@dataclass
class Blocked(Plan):
    """While the server thinks in the first turn, nobody reads `side`, and its way out is full."""

    side: str
    full: asyncio.Event = field(default_factory=asyncio.Event)
    cut_s: float = 0

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        # The last message before the server thinks. After 2.5 s it would say that it still does,
        # and cut the connection for that blocked write.
        last = {"D": "transcript", "S": "reply_begin"}[self.side]
        if m["type"] == last and not self.full.is_set():
            await call.say("D", op, payload)
            await block(call, self.side)
            self.full.set()
            if self.side == "D":
                self.cut_s = await until_cut(call, "D", 5)
            return []
        if m["type"] == "cancel" and self.side == "S":
            await self.full.wait()
            for _ in range(3):  # Only a write tells us that the server has gone.
                await flood(call, "S")
            assert not call.ends["D"].transport.is_closing(), "cut before the cancel"
            await call.say("S", op, payload)
            self.cut_s = await until_cut(call, "S", 2)
            return []
        return [(op, payload)]


@pytest.mark.parametrize("side", "DS")
async def test_abort_against_a_blocked_side(sim: Build, side: str) -> None:
    """FEN-8: what cannot be written in time ends the connection. The next one works.

    The server gets a cancel that it cannot answer. The robot cannot even write its pongs, and
    gives up after an ordinary blocked write. FW-062 tests its cancel in that state.
    """
    plan = Blocked(side)
    steps = ["wait online", "talk c31", "wait thinking"]
    steps += ["sleep 1200", "cancel"] if side == "S" else ["wait offline"]
    async with serving(SLOW) as server, relaying(server, plan) as relay:
        run = await talk(sim.sim, relay, [*steps, *AGAIN], "--no-follow")
        first, second = relay.calls
        assert plan.full.is_set() and first.closes == {}, "a close passed the blocked writer"
        assert first.sent("S", "media_begin") == first.sent(side, "cancelled") == []
        assert [m["samples"] for m in second.sent("S", "media_end")] == [played(SHORT)]
    if side == "S":
        assert 0 < plan.cut_s <= SEEN_S
    stops = {"D": {"turns_broken": 1}, "S": {"cancels": 1}}[side]
    run.check(turns_completed=1, sessions=2, played_samples=played(SHORT), **stops)
