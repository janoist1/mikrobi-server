"""Both cancels in flight, end to end: SV-017's dialogue, this adapter and the PR-005 device
model with a delay in each direction and a loudspeaker that plays in real time."""

import random
from collections import deque

import pytest

from mikrobi.sessions.core.ports import Effect, Frame
from tests.harness.clock import Clock, settle
from tests.harness.transport import decode, encode
from tests.pr_005.model import Message, Receive
from tests.sv_006.test_session import Peer
from tests.sv_021.home import QUIET, VOICE, Device, House, conversation
from tests.sv_021.rig import MS

pytestmark = pytest.mark.asyncio
STEP = 5 * MS


class Far(Device):
    """The device behind a slow line. The observer of the near one cannot judge a crossing,
    so only the device's own rules count here."""

    clock: Clock

    def __init__(self) -> None:
        self.up: deque[tuple[int, Frame]] = deque()
        self.down: deque[tuple[int, Frame]] = deque()
        self.delay = (0, 0)
        self.late: list[bool] = []
        super().__init__()
        self.playing = False

    async def send(self, frame: Frame, allowed: object, committed: Effect) -> None:
        def taken() -> None:
            committed()
            if self.sent[1:]:
                self.down.append((self.clock.now + self.delay[1], frame))

        await Peer.send(self, frame, allowed, taken)  # type: ignore[arg-type]

    def _emit(self, effects: tuple[Message, ...]) -> None:
        for effect in effects:
            if effect["effect"] == "send" and effect["message"]["type"] != "hello":
                message = encode(effect["message"], "s1")
                self.up.append((self.clock.now + self.delay[0], message))

    def deliver(self) -> None:
        while self.up and self.up[0][0] <= self.clock.now:
            self.incoming.put_nowait(self.up.popleft()[1])
        while self.down and self.down[0][0] <= self.clock.now:
            message = decode(self.down.popleft()[1], self.device)
            active = self.device.active
            step = self.device.step(Receive(message))
            if step.verdict == "discard":
                self.late.append(active)
                continue
            assert step.verdict == "accept", (step, message)
            if message["type"] != "media":
                self.flow.append(message["type"])
            self._emit(step.effects)


async def turn(house: House, robot: Far, cancels: tuple[int, int] | None) -> None:
    """One question. The device and the server cancel at these times, if at all."""
    clock, start = house.clock, house.clock.now
    robot.open_upload("auto")
    number, play_at, frames = robot.device.turn.id, 0, 0
    waiting = {"device": cancels[0], "server": cancels[1]} if cancels else {}
    while robot.device.active or robot.up or robot.down or waiting:
        at = clock.now - start
        assert at < 30_000 * MS, "the turn stays open"
        if robot.uploading and at % (20 * MS) == 0:
            payload = VOICE if at < 600 * MS else QUIET
            robot.act("frame", valid=320, payload=payload, work=robot.work)
        live = robot.device.streams["down"]
        if live and at >= play_at and (live.position > live.played or live.ended):
            frames, play_at = frames + 1, at + 20 * MS
            fields = {"sid": "s1", "turn": number, "stream": live.id}
            robot.act("render", report=frames % 5 == 1, **fields)
        if at >= waiting.get("device", at + 1):
            del waiting["device"]
            if robot.device.active:
                robot.act("cancel", reason="button")
        if at >= waiting.get("server", at + 1):
            del waiting["server"]
            wire = house.room.wire
            if wire.number == number and house.room.session.live(wire.fence):
                house.room.session.cancel(wire.fence, wire.frame("cancel", reason="shutdown"))
        await settle()
        robot.deliver()
        await settle()
        assert not robot.closed, (house.room.link.errors, robot.flow)
        await clock.advance(STEP)


@pytest.mark.parametrize("delay", [(5, 30), (30, 5), (80, 80)])
async def test_cancels_that_cross_on_the_way(delay: tuple[int, int]) -> None:
    """Any moment of a turn. Afterwards the next turn works, so both sides agree again."""
    draw = random.Random(delay[0])
    crossed = 0
    for at in range(100, 5100, 700):
        async with conversation(healthy=False, robot=Far) as house:
            robot = house.robot
            assert isinstance(robot, Far)
            robot.clock, robot.delay = house.clock, (delay[0] * MS, delay[1] * MS)
            house.ears.text = "Számolj!"
            house.brain.steps = (3500 * MS, "Egy kettő. ", "Három négy.")
            gap = draw.randrange(-max(delay), max(delay)) // 5 * 5
            await turn(house, robot, (at * MS, (at + gap) * MS))
            controls = [m for m in robot.flow if m.startswith("cancel")]
            crossed += controls == ["cancel", "cancelled"]
            assert controls and not any(robot.late), "nothing late reaches a live turn"
            robot.flow.clear()
            await turn(house, robot, None)
            assert robot.flow[-1] == "turn_end"
    assert crossed, "no pair of cancels crossed"
