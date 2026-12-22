"""Random reconnect histories of two robots against the PR-005 reference model."""

import asyncio
import json
from contextlib import AsyncExitStack
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.pr_005 import roles
from tests.pr_005.model import Do, Message, Policy, Receive, Step
from tests.sv_022.rig import Link, Rig, hello, turns

ROBOTS = ("robot-a", "robot-b")
WINDOW_MS = 60_000
Robots = st.sampled_from(ROBOTS)
Steps = st.one_of(
    # Which earlier session of any robot to offer, and how far from its last written end.
    st.tuples(
        st.just("connect"), Robots, st.none() | st.integers(0, 5), st.sampled_from([0, 0, 0, -1, 1])
    ),
    st.tuples(st.just("turn"), Robots, st.sampled_from(["turn_end", "cancelled"]), st.just(0)),
    st.tuples(st.just("unwritten"), Robots, st.sampled_from(["turn_end", "cancel"]), st.just(0)),
    st.tuples(st.sampled_from(["confirm", "drop", "revoke"]), Robots, st.none(), st.just(0)),
    st.tuples(
        st.just("wait"), Robots, st.none(), st.sampled_from([1, 1000, WINDOW_MS, WINDOW_MS + 1])
    ),
)


class Robot:
    """One connection of the real server beside its own reference server."""

    def __init__(self, name: str) -> None:
        self.scope = roles.Scope(name, "device-" + name[-1], "home-" + name[-1])
        self.model = roles.Server(
            Policy(board="sim", caps=("half_duplex", "cancel", "playout", "resume", "jobs"))
        )
        self.link: Link | None = None
        self.turn = 0


class Pair:
    def __init__(self, stack: AsyncExitStack[Any]) -> None:
        self.rig, self.stack = Rig(), stack
        self.robots = {name: Robot(name) for name in ROBOTS}
        self.sessions: list[tuple[Robot, str, str, int]] = []  # Robot, both sids, written turns.
        self.states: set[str] = set()

    def model(self, robot: Robot, event: Do | Receive) -> Step:
        step = robot.model.step(event, self.rig.clock.now // 1000)
        assert step.verdict == "accept", step
        return step

    async def connect(self, robot: Robot, chosen: int | None, shift: int) -> None:
        sid = twin = None
        turn = 0
        if chosen is not None and self.sessions:
            owner, sid, twin, written = self.sessions[-1 - chosen % len(self.sessions)]
            turn = max(0, written + shift)
            # Each robot has its own reference server, which cannot know a foreign session.
            twin = twin if owner is robot else "foreign"
        old = robot.link
        robot.link = await self.stack.enter_async_context(self.rig.link(robot.scope.principal))
        assert old is None or old.transport.closed
        self.model(robot, Do("admit", {"scope": robot.scope}))
        offer: Message = json.loads(hello(twin, turn))
        step = self.model(robot, Receive(offer))
        (ack,) = [e["message"] for e in step.effects if e["effect"] == "send"]
        (context,) = [e["turns"] for e in step.effects if e["effect"] == "context"]
        state = await robot.link.greet(hello(sid, turn))
        assert (state, turns(robot.link.owner.context)) == (
            ack["resume_state"],
            [number for _, number in context],
        )
        assert len(robot.link.transport.sent) == 1
        self.states.add(str(state))
        robot.turn = 0
        self.sessions.append((robot, robot.link.sid, ack["sid"], 0))

    async def end_turn(self, robot: Robot, end: str, written: bool) -> None:
        link = robot.link
        assert link is not None
        robot.turn += 1
        link.owner.confirm()
        opener = dict(type="wake_event", turn=robot.turn, source="button", greeting=True)
        self.model(robot, Receive(opener))
        if not written:
            link.transport.ready.clear()
            self.model(robot, Do("block"))
        await link.turn(robot.turn, end)
        if end == "turn_end":
            args = dict(sid=robot.model.sid, turn=robot.turn, outcome="failed")
            self.model(robot, Do("complete", args))
        elif end == "cancel":
            self.model(robot, Do("cancel", {"reason": "timeout"}))
        else:
            self.model(robot, Receive(dict(type="cancel", turn=robot.turn, reason="button")))
        if not written:
            return self.drop(robot)
        at = max(i for i, session in enumerate(self.sessions) if session[0] is robot)
        self.sessions[at] = (*self.sessions[at][:3], robot.turn)

    def drop(self, robot: Robot) -> None:
        assert robot.link is not None
        robot.link.session.close()
        self.model(robot, Do("disconnect"))
        robot.link = None

    async def step(self, kind: str, name: str, what: Any, number: int) -> None:
        robot = self.robots[name]
        if kind == "connect":
            await self.connect(robot, what, number)
        elif kind == "wait":
            await self.rig.clock.advance(number * 1000)
        elif kind == "revoke":
            home = "home-" + name[-1]
            self.rig.assign("device-" + name[-1], name, "home-none")
            self.rig.assign("device-" + name[-1], name, home)
            self.rig.owners.check()
            assert robot.link is None or robot.link.transport.closed == [1008]
            self.model(robot, Do("revoke", {"principal": name}))
            robot.link = None
        elif robot.link is None:
            return
        elif kind == "confirm":
            robot.link.owner.confirm()
            self.model(robot, Receive(dict(type="health", uptime_ms=0, counters={})))
        elif kind == "drop":
            self.drop(robot)
        else:
            await self.end_turn(robot, what, kind == "turn")


async def replay(steps: list[tuple[str, str, Any, int]]) -> set[str]:
    async with AsyncExitStack[Any]() as stack:
        pair = Pair(stack)
        for step in steps:
            await pair.step(*step)
        return pair.states


@given(st.lists(Steps, max_size=24))
def test_histories_match_the_reference(steps: list[tuple[str, str, Any, int]]) -> None:
    # The factory keeps the loop that pytest-asyncio owns for this thread in place.
    asyncio.run(replay(steps), loop_factory=asyncio.new_event_loop)


@pytest.mark.asyncio
async def test_a_long_history_reaches_every_state() -> None:
    a, b = ROBOTS
    steps: list[tuple[str, str, Any, int]] = [
        ("connect", a, None, 0),
        ("turn", a, "turn_end", 0),
        ("turn", a, "cancelled", 0),
        ("connect", b, 0, 0),
        ("connect", a, 1, 0),
        ("unwritten", a, "cancel", 0),
        ("connect", a, 0, 0),
        ("confirm", a, None, 0),
        ("connect", a, 0, 1),
    ]
    assert await replay(steps) == {"fresh", "context", "expired"}
