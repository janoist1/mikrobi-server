"""The scenarios of the task card. The device model checks every frame of the server."""

import asyncio

import pytest

from mikrobi.dialogue.turn.turn import CALLED, FILLERS
from tests.harness.clock import settle
from tests.sv_014.test_unwind import slow_passes
from tests.sv_021.home import QUIET, VOICE, House, conversation
from tests.sv_021.rig import MS, SECOND

pytestmark = pytest.mark.asyncio
# The device renders on arrival. A 1,200-sample character of the speech double is 50 ms.
ANSWER = ["reply_begin:answer", "media_begin:answer"]


async def test_wake_then_follow_up() -> None:
    async with conversation() as house:
        house.wake()
        assert await house.run() == [
            "reply_begin:greeting",
            "media_begin:greeting",
            f"cue:{CALLED[0]}",
            "media_end",
            "turn_end:ok:listen",
        ]
        await house.ask("Mi újság?")
        assert await house.run() == [
            "listen_close:endpoint",
            "transcript:Mi újság?",
            *ANSWER,
            "cue:Jó napot!",
            "media_end",
            "turn_end:ok:listen",
        ]
        await house.ask("És most?", "manual")
        assert (await house.run())[-1] == "turn_end:ok:idle"
        assert house.remembered == [("Mi újság?", "Jó napot!"), ("És most?", "Jó napot!")]


async def test_wake_without_greeting_then_upload_in_the_same_turn() -> None:
    async with conversation() as house:
        house.wake(greeting=False)
        await house.run(9 * SECOND)
        assert house.robot.flow == []
        await house.ask("Mi újság?")
        assert (await house.run())[-1] == "turn_end:ok:listen"
        assert house.robot.device.turn.id == 1


@pytest.mark.parametrize("delay", [0, 1500 * MS])
async def test_first_packet_fast_or_delayed(delay: int) -> None:
    """Thinking and playout are separate: the stream opens with its first audio, not before."""
    async with conversation() as house:
        house.mouth.opening_us = delay
        house.robot.playing = False
        await house.ask("Mi újság?")
        flow = await house.run(0)
        if delay:
            assert flow[-1] == "reply_begin:answer"
            await house.run(delay - 10 * MS)
            assert flow[-1] == "reply_begin:answer"
            assert not any(m["type"] == "media" for m in house.robot.log)
            assert not house.room.adapter.speaking
        await house.run(20 * MS)
        kinds = [m["type"] for m in house.robot.log]
        assert kinds.index("media_begin") < kinds.index("cue") < kinds.index("media")
        # Sent is not played. The device decides when speaking starts.
        assert not house.room.adapter.speaking
        house.robot.act("render", sid="s1", turn=1, stream=2, report=True)
        await settle()
        assert house.room.adapter.speaking
        house.robot.playing = True
        house.robot.render()
        assert (await house.run())[-1] == "turn_end:ok:listen"
        assert not house.room.adapter.speaking


async def test_filler_then_answer_are_two_streams() -> None:
    async with conversation() as house:
        house.brain.steps = (4 * SECOND, "Megvan.")
        await house.ask("Mennyi az?")
        flow = await house.run()
        assert flow[2:] == [
            "reply_begin:answer",
            "media_begin:filler",
            f"cue:{FILLERS[0]}",
            "media_end",
            "media_begin:answer",
            "cue:Megvan.",
            "media_end",
            "turn_end:ok:listen",
        ]
        assert [m["stream"] for m in house.robot.log if m["type"] == "media_begin"] == [2, 4]
        # A filler is not part of the conversation.
        assert house.remembered == [("Mennyi az?", "Megvan.")]


async def test_next_capture_follows_the_final_drain() -> None:
    async with conversation() as house:
        house.robot.playing = False
        await house.ask("Mi újság?")
        await house.run(700 * MS)
        assert house.robot.flow[-1] == "media_end"
        # Everything was sent, and the turn still belongs to the loudspeaker.
        assert house.room.session.live(house.room.wire.fence)
        house.robot.playing = True
        house.robot.render()
        assert (await house.run(10 * MS))[-1] == "turn_end:ok:listen"
        await house.ask("És most?")
        await house.run()


async def test_absent_drain_ends_the_turn() -> None:
    """The device plays everything and its last report never comes."""
    async with conversation() as house:
        house.robot.playing = False
        await house.ask("Mi újság?")
        await house.run(900 * MS)
        assert house.robot.flow[-1] == "media_end"
        await house.run(3 * SECOND)
        assert house.robot.flow[-1] == "cancel:timeout"
        house.robot.playing = True
        await house.ask("És most?")
        assert (await house.run())[-1] == "turn_end:ok:listen"
        # Nothing of the first answer was reported as played.
        assert house.remembered[0] == ("Mi újság?", "")


async def test_only_played_text_is_remembered() -> None:
    async with conversation() as house:
        house.brain.steps = ("Első mondat. Második mondat.",)
        house.robot.playing = False
        await house.ask("Mesélj!")
        await house.run(300 * MS)
        cues = [m["sample"] for m in house.robot.log if m["type"] == "cue"]
        assert cues[0] == 0
        frames = 1200 * len("Első mondat.") // 480
        for _ in range(frames):
            await house.run(20 * MS)
            house.robot.act("render", sid="s1", turn=1, stream=2, report=True)
            await settle()
        assert house.remembered == [("Mesélj!", "Első mondat.")]
        # The position in `cancelled` counts too, and it is one frame short of the next sentence.
        house.robot.act("cancel", reason="button")
        await house.run(1 * SECOND)
        assert house.robot.flow[-1] == "cancelled"
        assert house.remembered == [("Mesélj!", "Első mondat.")]


SWEEP_US = 8 * SECOND


async def talk_until(house: House, at: int) -> None:
    house.ears.text, house.ears.late_us = "Számolj!", 300 * MS
    house.mouth.opening_us = 70 * MS
    house.brain.steps = (4 * SECOND, "Egy kettő. ", 200 * MS, "Három négy. ", 200 * MS, "Öt.")
    house.listen()
    await settle()
    while house.clock.now < at:
        if house.robot.uploading:
            payload = VOICE if house.clock.now < 600 * MS else QUIET
            house.robot.act("frame", valid=320, payload=payload, work=house.robot.work)
        await house.clock.advance(min(20 * MS, at - house.clock.now))


@pytest.mark.parametrize("cause", ["robot", "server"])
@pytest.mark.parametrize("passes", [0, 3])
async def test_cancel_anywhere_is_quiet_within_the_budget(cause: str, passes: int) -> None:
    reached: set[str] = set()
    for at in range(0, SWEEP_US, 370 * MS):
        async with conversation() as house:
            await talk_until(house, at)
            session, wire = house.room.session, house.room.wire
            if not session.live(wire.fence):
                continue
            reached.add(house.robot.flow[-1].split(":")[0] if house.robot.flow else "capture")
            if cause == "robot":
                house.robot.act("cancel", reason="button")
                await slow_passes(house.clock, passes)
            else:
                assert session.cancel(wire.fence, wire.frame("cancel", reason="shutdown"))
            await slow_passes(house.clock, 5)
            await settle()
            marks = session.trace.markers
            start, stop = (
                marks[f"server_abort_{name}"] for name in ("received", "local_work_stopped")
            )
            assert start is not None and stop is not None and stop - start <= 100 * MS
            assert house.robot.flow[-1].startswith("cancel")
            flow = list(house.robot.flow)
            await house.run(40 * SECOND)
            assert house.robot.flow == flow, "output after the fence"
            house.brain.steps, house.ears.late_us, house.mouth.opening_us = ("Rendben.",), 0, 0
            await house.ask("És most?")
            assert (await house.run())[-1] == "turn_end:ok:listen"
    assert reached >= {"capture", "listen_close", "reply_begin"}
    assert reached & {"cue", "media_end", "media_begin"}


async def test_lost_socket_leaves_nothing() -> None:
    for at in range(0, SWEEP_US, 900 * MS):
        async with conversation(healthy=False) as house:
            await talk_until(house, at)
            house.robot.incoming.put_nowait(None)
            await settle()
            assert not house.room.session.check()
            assert house.mouth.open == 0
            assert not [t for t in asyncio.all_tasks() if t.get_name() == "turn"]
