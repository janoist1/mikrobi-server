"""The scenarios of the task card. The device model checks every frame of the server."""

import asyncio

import pytest

from mikrobi.language.hu.replies import CALLED, FAREWELLS, FILLERS
from tests.harness.clock import settle
from tests.sv_014.test_unwind import slow_passes
from tests.sv_021.home import QUIET, VOICE, House, conversation
from tests.sv_021.rig import MS, SECOND
from tests.sv_022.rig import Rig as Home
from tests.sv_022.rig import hello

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
        await house.run(200 * MS)
        await house.play_all_but_the_last_frame()
        await house.run(500 * MS)
        assert house.robot.flow[-1] == "media_end"
        # Everything was sent, and the turn still belongs to the loudspeaker.
        assert house.room.session.live(house.room.wire.fence)
        house.robot.playing = True
        house.robot.render()
        assert (await house.run(10 * MS))[-1] == "turn_end:ok:listen"
        await house.ask("És most?")
        await house.run()


async def test_absent_drain_ends_the_turn() -> None:
    """The device stops at its last frame, so its last report never comes."""
    async with conversation() as house:
        house.robot.playing = False
        await house.ask("Mi újság?")
        await house.run(200 * MS)
        await house.play_all_but_the_last_frame()
        await house.run(9_900 * MS)
        assert house.robot.flow[-1] == "media_end"
        await house.run(110 * MS)  # 10 s after the last progress.
        assert house.robot.flow[-1] == "cancel:timeout"
        house.robot.playing = True
        await house.ask("És most?")
        assert (await house.run())[-1] == "turn_end:ok:listen"
        # The sentence of the first answer never got to its end.
        assert house.remembered[0] == ("Mi újság?", "")


async def test_without_reports_the_rest_of_the_reply_stays_here() -> None:
    """SV-016 credits playback for one report period. Then it only waits for the network."""
    async with conversation() as house:
        house.robot.playing = False
        await house.ask("Mi újság?")
        await house.run(400 * MS)
        sent = [m for m in house.robot.log if m["type"] == "media"]
        assert 0 < len(sent) < 23, "the whole reply is 450 ms"
        await house.run(500 * MS)
        assert [m for m in house.robot.log if m["type"] == "media"] == sent
        await house.run(9_000 * MS)
        assert house.robot.flow[-1] == "cue:Jó napot!"
        await house.run(200 * MS)
        assert house.robot.flow[-1] == "cancel:timeout"


async def test_a_farewell_ends_the_text_that_a_resume_would_get() -> None:
    async with conversation() as house:
        await house.ask("Mi újság?")
        await house.run()
        house.robot.playing = False
        await house.ask("Köszi, menj aludni.")
        await house.run(200 * MS)
        await house.play_all_but_the_last_frame()
        assert restored(house) == ["Mi újság?"], "not before the end of the farewell is out"
        house.robot.playing = True
        house.robot.render()
        assert (await house.run(10 * MS))[-1] == "turn_end:ok:sleep"
        assert restored(house) == []
        await house.ask("Itt vagy?")
        await house.run()
        assert restored(house) == ["Itt vagy?"]


def cancel(house: House, side: str) -> None:
    if side == "robot":
        house.robot.act("cancel", reason="button")
    else:
        wire = house.room.wire
        assert house.room.session.cancel(wire.fence, wire.frame("cancel", reason="shutdown"))


@pytest.mark.parametrize("side", ["robot", "server"])
async def test_a_cancelled_farewell_ends_nothing(side: str) -> None:
    """One frame is missing, so its drain was never confirmed."""
    async with conversation() as house:
        await house.ask("Mi újság?")
        await house.run()
        house.robot.playing = False
        await house.ask("Köszi, menj aludni.")
        await house.run(200 * MS)
        await house.play_all_but_the_last_frame()
        cancel(house, side)
        await house.run(1 * SECOND)
        assert house.robot.flow[-1].startswith("cancel")
        assert restored(house) == ["Mi újság?", "Köszi, menj aludni."]
        assert house.remembered[1] == ("Köszi, menj aludni.", "")


@pytest.mark.parametrize("side", ["robot", "server"])
@pytest.mark.parametrize("passes", [0, 2, 50])
async def test_a_farewell_is_over_with_its_drain(side: str, passes: int) -> None:
    """The line is blocked, so turn_end cannot go out before either side cancels."""
    async with conversation() as house:
        await house.ask("Mi újság?")
        await house.run()
        house.robot.playing = False
        await house.ask("Köszi, menj aludni.")
        await house.run(200 * MS)
        await house.play_all_but_the_last_frame()
        room = house.room
        assert restored(house) != []
        house.robot.drained.clear()
        busy = room.text("error", turn=2, code="busy", fatal=False)
        assert room.session.send(room.session.socket_fence, busy)
        await settle()
        house.robot.playing = True
        house.robot.render()
        for _ in range(20):
            if room.wire._link.conversation():
                break
            await asyncio.sleep(0)
        assert room.wire._link.conversation() == 1, "the report has been read"
        for _ in range(passes):
            await asyncio.sleep(0)
        assert room.closed is None and restored(house) == ["Mi újság?"], "turn 2 is not over"
        cancel(house, side)
        await settle()
        house.robot.drained.set()
        await house.run(1 * SECOND)
        assert house.robot.flow[-1] == ("cancelled" if side == "robot" else "cancel:shutdown")
        assert restored(house) == [], "no later position brings it back"
        await house.ask("Szia!")
        assert (await house.run())[-1] == "turn_end:ok:listen", "a new conversation"
        assert restored(house) == ["Szia!"]


@pytest.mark.parametrize("written", [False, True])
async def test_a_reconnect_after_a_farewell_gets_the_turns_that_it_offers(written: bool) -> None:
    """The socket is lost after the drain, right before or after turn_end is out."""
    home = Home()
    async with conversation(healthy=False, home=home) as house:
        await house.ask("Mi újság?")
        await house.run()
        house.robot.playing = False
        await house.ask("Köszi, menj aludni.")
        await house.run(200 * MS)
        await house.play_all_but_the_last_frame()
        if not written:
            house.robot.ready.clear()
        house.robot.playing = True
        house.robot.render()
        await house.run(10 * MS)
        assert house.robot.flow[-1] == ("turn_end:ok:sleep" if written else "media_end")
        assert house.room.session.check()
        house.robot.incoming.put_nowait(None)
        await settle()
        assert not house.room.session.check()
    assert await resumed(home, 1) == ["Mi újság?"]
    assert await resumed(home, 2) == ([] if written else None)


async def resumed(home: Home, offered: int) -> list[str] | None:
    """What a new socket gets for its offer. None if it is refused."""
    async with home.link() as link:
        state = await link.greet(hello("s1", offered))
        return [text.heard for text in link.owner.context] if state == "context" else None


async def test_a_farewell_without_a_sound_is_over_as_well() -> None:
    async with conversation() as house:
        await house.ask("Mi újság?")
        await house.run()
        house.mouth.refusals = dict.fromkeys(FAREWELLS, 1_000)
        await house.ask("Köszi, menj aludni.")
        assert (await house.run())[-1] == "turn_end:failed:sleep"
        assert restored(house) == []


LATER = 121 * SECOND  # SV-017 ends a conversation after 120 s of silence.


@pytest.mark.parametrize("pause", [LATER, 60 * SECOND])
async def test_a_question_after_a_long_silence_starts_the_text_anew(pause: int) -> None:
    async with conversation() as house:
        for text in ("Mi újság?", "És most?"):
            await house.ask(text)
            await house.run(5 * SECOND)
        await house.run(pause)
        assert restored(house) == ["Mi újság?", "És most?"], "no timer ends a conversation"
        await house.ask("Itt vagy?")
        await house.run(5 * SECOND)
        before = [] if pause == LATER else ["Mi újság?", "És most?"]
        assert restored(house) == [*before, "Itt vagy?"]


async def test_a_greeting_after_a_long_silence_starts_the_text_anew() -> None:
    async with conversation() as house:
        await house.ask("Mi újság?")
        await house.run(LATER + 5 * SECOND)
        house.robot.playing = False
        house.wake()
        await house.run(100 * MS)
        assert house.robot.flow[0] == "reply_begin:greeting" and restored(house) == ["Mi újság?"]
        house.robot.act("cancel", reason="button")
        await house.run(1 * SECOND)
        assert restored(house) == []


@pytest.mark.parametrize("text", ["", "Itt vagy?"])
async def test_a_voice_after_a_long_silence_counts_however_its_turn_ends(text: str) -> None:
    """Cancelled before and after its words are known."""
    async with conversation() as house:
        await house.ask("Mi újság?")
        await house.run(LATER + 5 * SECOND)
        house.robot.playing = False
        if text:
            house.brain.steps = (4 * SECOND, "Igen.")
            await house.ask(text)
            await house.run(100 * MS)
        else:
            house.listen()
            await house.hear(600, voiced=True)
        house.robot.act("cancel", reason="button")
        await house.run(1 * SECOND)
        assert house.robot.flow[-1] == "cancelled"
        assert restored(house) == ([text] if text else [])


@pytest.mark.parametrize("mode", ["auto", "manual"])
@pytest.mark.parametrize("cancelled", [True, False])
async def test_a_voice_after_a_long_silence_counts_with_the_end_of_its_turn(
    mode: str, cancelled: bool
) -> None:
    """The socket is lost as soon as `cancelled` is out, or before the turn has any end."""
    home = Home()
    async with conversation(healthy=False, home=home) as house:
        await house.ask("Mi újság?")
        await house.run(LATER + 5 * SECOND)
        house.listen(mode)
        # Only the close releases a manual capture that is shorter than the detector's window.
        await house.hear(600 if mode == "auto" else 20, voiced=True)
        if mode == "manual":
            house.robot.act("stop", reason="stop", work=house.robot.work)
        if cancelled:
            house.robot.act("cancel", reason="button")
            for _ in range(50):
                if house.robot.flow[-1:] == ["cancelled"]:
                    break
                await asyncio.sleep(0)
            assert house.robot.flow[-1] == "cancelled"
        house.robot.incoming.put_nowait(None)
        await settle()
        assert not house.room.session.check()
    assert await resumed(home, 1) == ["Mi újság?"]
    assert await resumed(home, 2) == ([] if cancelled else None)


def restored(house: House) -> list[str]:
    """What the device would get back if the socket were lost now."""
    owner = house.room.link.owner
    record = owner._record(house.clock.now)
    assert record is not None
    context, _ = record[1].restore(record[1].settled)
    return [text.heard for text in context]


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
