"""Cancellation at any point leaves nothing behind, also on a slow event loop."""

import asyncio

import pytest

from tests.harness.clock import settle
from tests.sv_014.test_unwind import slow_passes
from tests.sv_017.rig import MS, SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio
# Listening, recognition, the wait for the model, the filler, a two-part answer.
RECOGNITION_US, MODEL_US = 300 * MS, 5 * SECOND
END_US = 9 * SECOND


def arrange(rig: Rig) -> None:
    rig.ears.late_us = RECOGNITION_US
    rig.mouth.opening_us = 70 * MS
    rig.brain.steps = (MODEL_US, "Egy kettő. ", 200 * MS, "Három négy. ", 200 * MS, "Öt.")
    rig.ears.text = "Számolj!"


async def talk_until(rig: Rig, at: int) -> None:
    rig.listen()
    while rig.clock.now < at:
        if rig.robot.uploading:
            payload = "voice" if rig.clock.now < 600 * MS else ""
            rig.robot.act("frame", valid=320, payload=payload, work=rig.robot.work)
        await rig.clock.advance(min(20 * MS, at - rig.clock.now))


async def test_the_sweep_covers_the_whole_turn() -> None:
    async with conversation() as rig:
        arrange(rig)
        await talk_until(rig, END_US)
        kinds = [step.split(":")[0] for step in rig.robot.flow]
        assert kinds.count("media_begin") == 2 and kinds.count("cue") == 4
        assert rig.robot.flow[-1] == "turn_end:ok:listen"


@pytest.mark.parametrize("cause", ["robot", "server"])
@pytest.mark.parametrize("passes", range(4))
async def test_cancel_anywhere(passes: int, cause: str) -> None:
    reached: set[str] = set()
    for at in range(0, END_US, 270 * MS):
        async with conversation() as rig:
            arrange(rig)
            await talk_until(rig, at)
            await slow_passes(rig.clock, passes)
            if rig.ended:
                continue
            reached.add(rig.robot.flow[-1].split(":")[0] if rig.robot.flow else "capture")
            if cause == "robot":
                rig.robot.act("cancel", reason="button")
            else:
                assert rig.session.cancel(rig.fence, rig.wire.frame("cancel", reason="shutdown"))
            # The cutoff leaves five passes of 10 ms to unwind and join.
            await slow_passes(rig.clock, 5)
            assert rig.ended, f"still running after a cancel at {at}"
            assert rig.mouth.open == 0
            await settle()
            assert rig.clock.pending == 0
            assert rig.robot.flow[-1].startswith("cancel")
            flow, said = list(rig.robot.flow), len(rig.mouth.said)
            assert rig.brain.emit is None or not rig.brain.emit(rig.fence, "Késő. Szöveg.")
            await rig.run(60 * SECOND)
            assert rig.robot.flow == flow and len(rig.mouth.said) == said
            await follow_up(rig)
    assert reached >= {"capture", "listen_close", "reply_begin", "cue", "media_end"}


async def follow_up(rig: Rig) -> None:
    rig.brain.steps, rig.ears.late_us, rig.mouth.opening_us = ("Rendben.",), 0, 0
    await rig.ask("És most?")
    assert (await rig.run())[-1] == "turn_end:ok:listen"
    assert rig.brain.prompts[-1].text == "És most?"
    assert "Késő" not in rig.talk.history.context(4_000)


async def test_lost_socket_ends_the_turn() -> None:
    for at in range(0, END_US, 700 * MS):
        before = asyncio.all_tasks()
        rig = Rig()
        async with asyncio.TaskGroup() as jobs:
            async with rig.session.open():
                rig.begin(jobs)
                arrange(rig)
                await talk_until(rig, at)
            await settle()
            assert asyncio.all_tasks() == before
            assert rig.clock.pending == 0 and rig.mouth.open == 0


async def test_crossed_cancels() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        await rig.run(100 * MS)
        rig.robot.act("cancel", reason="button")
        assert not rig.session.cancel(rig.fence, rig.wire.frame("cancel", reason="timeout"))
        await settle()
        assert rig.robot.flow[-1] == "cancelled"
        await follow_up(rig)


async def test_cancel_during_the_patience_for_a_busy_provider() -> None:
    for busy in ("model", "speech"):
        async with conversation() as rig:
            if busy == "model":
                rig.brain.refusals = 99
            else:
                rig.mouth.refusals = {"Jó napot": 99}
            await rig.ask("Mi újság?")
            await rig.run(450 * MS)
            rig.robot.act("cancel", reason="button")
            await rig.run(0)
            assert rig.ended and rig.clock.pending == 0
            rig.brain.refusals, rig.mouth.refusals = 0, {}
            await follow_up(rig)


async def test_late_input_and_reports_of_an_old_turn() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        await rig.run(100 * MS)
        old, old_wire, old_fence = rig.turn, rig.wire, rig.fence
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        await rig.ask("És most?")
        heard = bytes(rig.ears.pcm)
        assert not rig.session.post(old_fence, old.stop)
        old_wire.progress(10**6)
        await rig.run()
        assert rig.ears.pcm == heard
        assert rig.robot.flow[-1] == "turn_end:ok:listen"


async def test_timer_that_fires_with_the_fence_does_nothing() -> None:
    async with conversation() as rig:
        rig.brain.steps = (9 * SECOND, "Késő.")
        await rig.ask("Mi újság?")
        await rig.run(2_490 * MS)
        rig.burst(10 * MS)
        assert rig.session.cancel(rig.fence, rig.wire.frame("cancel", reason="shutdown"))
        await rig.run()
        assert rig.mouth.fillers == [] and rig.robot.flow[-1] == "cancel:shutdown"


async def test_expired_limit_of_a_cancelled_turn_counts_no_timeout() -> None:
    async with conversation() as rig:
        rig.brain.steps = (60 * SECOND, "Késő.")
        await rig.ask("Mi újság?")
        await rig.run(29_990 * MS)
        rig.burst(10 * MS)
        assert rig.session.cancel(rig.fence, rig.wire.frame("cancel", reason="shutdown"))
        await rig.run()
        assert "timeouts" not in rig.session.trace.counters
