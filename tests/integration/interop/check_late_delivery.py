"""SV-068. One late packet that the relay has seen earns a second try, and nothing else does."""

import asyncio
from contextlib import nullcontext

import pytest

from tests.integration.interop.check_dialogue import flags
from tests.integration.interop.check_stalled_reply import SPOKEN, STEPS
from tests.integration.interop.delivery import Hiccup, check_underruns, explained, gaps, once_more
from tests.integration.interop.firmware import Build
from tests.integration.interop.relay import Arrival, Call, Frames, Plan, relaying
from tests.integration.interop.rig import Run, serving, talk
from tests.pr_005.model import Message

LATE_MS = 120
FRAME_US = 20_000


class Late(Plan):
    """These packets reach the relay LATE_MS late. It passes on the one before and stops reading."""

    def __init__(self, frame_ms: int, *packets: int) -> None:
        self.frame_ms, self.packets = frame_ms, packets

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        if sender == "S" and m["type"] == "media" and m["seq"] + 1 in self.packets:
            await call.say("D", op, payload)
            await asyncio.sleep((self.frame_ms + LATE_MS) / 1000)
            return []
        return [(op, payload)]


@pytest.mark.asyncio
async def test_the_late_packet_is_named_and_two_are_no_hiccup(sim: Build) -> None:
    async def listen(robot: int, frame_ms: int, *packets: int) -> tuple[Run, Call]:
        async with relaying(server, Late(frame_ms, *packets)) as relay:
            down = flags("20", str(frame_ms))
            run = await talk(sim.sim, relay, STEPS, *down, robot=robot, clips=(31,))
            (call,) = relay.calls
        run.check(sessions=1, turns_completed=1)
        assert run.report["underruns"] > 0, "the delay was not heard"
        return run, call

    async with serving(SPOKEN) as server:
        *once, twice = await asyncio.gather(
            listen(0, 20, 12), listen(1, 60, 12), listen(2, 20, 12, 60)
        )
    # The verdict on one packet is up to the machine too. The rule itself is tested below.
    for run, call in once:
        with pytest.raises(AssertionError, match=r"largest gaps: \d+ ms before packet 12 "):
            check_underruns(run, call)
    with pytest.raises(AssertionError, match=r"\d+ ms before packet (12|60) ") as two:
        check_underruns(*twice)
    assert two.type is AssertionError


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "faults,tries,passes",
    [
        ([None], 1, True),
        ([Hiccup("late"), None], 2, True),
        ([Hiccup("late"), Hiccup("late")], 2, False),
        ([AssertionError("dry"), None], 1, False),
    ],
)
async def test_a_hiccup_gets_one_more_try(
    faults: list[AssertionError | None], tries: int, passes: bool
) -> None:
    left = iter(faults)

    async def test() -> None:
        if fault := next(left):
            raise fault

    with nullcontext() if passes else pytest.raises(AssertionError):
        await once_more(test)()
    assert len(faults) - len(list(left)) == tries


def paced(late: dict[int, int]) -> list[Arrival]:
    """Two packets at once, then one per frame. `late` has the extra time before a packet."""
    now, found = 0, []
    for seq in range(20):
        now += (FRAME_US if seq > 1 else 0) + late.get(seq, 0) * 1000
        found.append(Arrival(2, seq, now))
    return found


@pytest.mark.parametrize(
    "underruns,late,excused",
    [
        (1, {}, False),
        (1, {5: 35}, False),  # A gap of 55 ms, which the audio still covers.
        (8, {5: 100}, True),  # 65 ms of silence are seven blocks at most, and one for timers.
        (9, {5: 100}, False),
        (4, {5: 100, 12: 100}, False),
    ],
)
def test_the_rule(underruns: int, late: dict[int, int], excused: bool) -> None:
    assert explained(underruns, gaps(paced(late)), FRAME_US) is excused


def test_the_pause_between_two_replies_is_no_delay() -> None:
    first = paced({})
    second = [Arrival(4, seq, at + 5_000_000) for _, seq, at in first]
    assert max(gaps([*first, *second])).us == FRAME_US
