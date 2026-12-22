"""SV-068. The network stalls in a reply and then delivers everything late at once.

The robot may hold 240 ms and the server paces it, but neither can stop what is already under
way. A stall costs a pause and never the reply (FW-072). The robots talk at the same time, so
this file is a real-time check: run it alone on a slow machine.
"""

import asyncio

import pytest

from tests.integration.interop.check_dialogue import flags
from tests.integration.interop.firmware import Build
from tests.integration.interop.relay import Call, Frames, Plan, relaying
from tests.integration.interop.rig import Run, Server, serving, talk
from tests.integration.interop.scripted import LONG, OWN, played, question, script
from tests.pr_005.model import Message

pytestmark = pytest.mark.asyncio

SPOKEN = "tests.integration.interop.check_stalled_reply:spoken"
STEPS = ["wait online", "talk c31", "wait playing", "wait idle", "quit"]
STALLS_MS = (0, 250, 300, 400)  # One robot each. The first one shows the reply without a stall.
SAMPLES_MS = 24
# The server keeps a robot one packet and one late timer ahead, and two packets start it.
BUFFERED_MS = 120
LATE_MS = 60  # Timers of this machine, block rounding and a new prime after the pause.

spoken = script((question(31), (LONG,)))


class Stall(Plan):
    """Nothing passes to the robot for a while, from one media packet on. TCP keeps the rest."""

    def __init__(self, packet: int, stall_ms: int) -> None:
        self.packet, self.stall_ms = packet, stall_ms
        self.seen = 0

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        if sender == "S" and m["type"] == "media":
            self.seen += 1
            if self.seen == self.packet:
                await asyncio.sleep(self.stall_ms / 1000)
        return [(op, payload)]


async def listen(sim: Build, server: Server, robot: int, packet: int, stall_ms: int) -> int:
    """The silence inside the reply in milliseconds, once the reply has proven to be complete."""
    async with relaying(server, Stall(packet, stall_ms)) as relay:
        run = await talk(sim.sim, relay, STEPS, *flags("20", "20"), robot=robot, clips=(31,))
        (call,) = relay.calls
    whole = played(LONG, OWN[robot])
    run.check(sessions=1, turns_completed=1, cancels=0, peer_cancels=0, played_samples=whole)
    assert call.sent("D", "cancel") == call.sent("S", "cancel") == []
    assert run.report["packets_down"] == len(call.sent("S", "media")) > packet + 20
    return silence_ms(run, whole)


def silence_ms(run: Run, samples: int) -> int:
    return (run.at("drained") - run.at("play")) // 1000 - samples // SAMPLES_MS


@pytest.mark.parametrize("packet", (3, 12, 20))
async def test_a_stall_pauses_the_reply_and_loses_nothing(sim: Build, packet: int) -> None:
    async with serving(SPOKEN) as server:
        smooth, *stalled = await asyncio.gather(
            *(listen(sim, server, robot, packet, ms) for robot, ms in enumerate(STALLS_MS))
        )
    pauses = {ms: found - smooth for ms, found in zip(STALLS_MS[1:], stalled, strict=True)}
    wrong = {ms: pause for ms, pause in pauses.items() if not -BUFFERED_MS <= pause - ms <= LATE_MS}
    assert not wrong, pauses
