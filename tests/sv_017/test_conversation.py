"""When a conversation is over, its history is gone. All times are virtual."""

import pytest

from mikrobi.dialogue.turn.capture import NO_SPEECH_SAMPLES
from mikrobi.dialogue.turn.ports import Cancel
from mikrobi.dialogue.turn.turn import CONVERSATION_US
from tests.sv_017.rig import MS, SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio


async def first_question(rig: Rig) -> None:
    """The clock stands at the end of the reply when it returns."""
    await rig.ask("Mi a kedvenc meséd?")
    while not rig.ended:
        await rig.run(10 * MS)
    quiet = rig.talk.quiet_at
    assert quiet is not None and rig.clock.now - quiet <= 10 * MS
    await rig.run(20 * MS - (rig.clock.now - quiet))


async def test_hello_after_a_long_silence_reaches_the_model() -> None:
    async with conversation() as rig:
        await first_question(rig)
        rig.ears.text = ""
        rig.listen()
        await rig.hear(8_100)
        assert (await rig.run(0))[-1] == "turn_end:empty:idle"
        await rig.run(12 * 3600 * SECOND)
        rig.greet()
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        await rig.ask("Szia Robi!")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.brain.prompts[-1].text == "Szia Robi!" and rig.brain.prompts[-1].context == ""
        await rig.ask("Szia Robi!")
        assert (await rig.run())[-1] == "turn_end:ok:sleep"


@pytest.mark.parametrize(("early", "kept"), [(1, True), (0, False)])
async def test_greeting_at_the_limit(early: int, kept: bool) -> None:
    async with conversation() as rig:
        await first_question(rig)
        await rig.run(CONVERSATION_US - 20 * MS - early)
        rig.greet()
        await rig.run()
        await rig.ask("És miért?")
        await rig.run()
        assert (rig.brain.prompts[-1].context != "") is kept


@pytest.mark.parametrize(("wait", "kept"), [(110, True), (121, False)])
async def test_question_without_a_greeting(wait: int, kept: bool) -> None:
    """The wake word alone opens the upload. The first voice decides."""
    async with conversation() as rig:
        await first_question(rig)
        await rig.run(wait * SECOND)
        await rig.ask("És miért?")
        await rig.run()
        assert (rig.brain.prompts[-1].context != "") is kept


async def test_a_long_question_belongs_to_the_moment_it_began() -> None:
    async with conversation() as rig:
        await first_question(rig)
        await rig.run(CONVERSATION_US - SECOND)
        rig.ears.text = "És miért?"
        rig.listen()
        await rig.hear(3_000, voiced=True)
        await rig.hear(4_000)
        await rig.run()
        assert rig.brain.prompts[-1].context != ""


async def test_a_voice_without_words_keeps_the_conversation() -> None:
    async with conversation() as rig:
        await first_question(rig)
        for _ in range(2):
            await rig.run(100 * SECOND)
            await rig.ask("")
            await rig.run(0)
        await rig.ask("És miért?")
        await rig.run()
        assert rig.brain.prompts[-1].context != ""


async def test_the_last_sound_of_a_voice_counts() -> None:
    async with conversation() as rig:
        await first_question(rig)
        rig.ears.text = ""
        rig.listen()
        await rig.hear(20_000, voiced=True)
        await rig.hear(4_000)
        await rig.run(110 * SECOND)
        await rig.ask("És miért?")
        await rig.run()
        assert rig.brain.prompts[-1].context != ""


async def test_silence_alone_does_not_keep_the_conversation() -> None:
    async with conversation() as rig:
        await first_question(rig)
        for _ in range(2):
            await rig.run(60 * SECOND)
            rig.ears.text = ""
            rig.listen()
            await rig.hear(8_100)
            await rig.run(0)
        assert not rig.talk.history.started


async def test_a_cancelled_upload_does_not_revive_an_old_conversation() -> None:
    async with conversation() as rig:
        await first_question(rig)
        await rig.run(CONVERSATION_US + SECOND)
        rig.listen()
        await rig.hear(200, voiced=True)
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        assert not rig.talk.history.started and rig.talk.conversation == 1
        await rig.ask("Szia Robi!")
        assert (await rig.run())[-1] == "turn_end:ok:listen"


async def test_the_number_tells_when_a_conversation_ended() -> None:
    """SV-021 compares it when a turn is over, to drop the older text of its record."""
    async with conversation() as rig:
        await first_question(rig)
        await rig.ask("Robi!")
        await rig.run()
        assert rig.talk.conversation == 0
        await rig.ask("Viszlát!")
        await rig.run(100 * MS)
        assert rig.talk.conversation == 0, "the farewell can still be cancelled"
        await rig.run()
        assert rig.talk.conversation == 1
        await rig.run(CONVERSATION_US)
        assert rig.talk.conversation == 1, "only a greeting or a voice asks"
        rig.greet()
        assert rig.talk.conversation == 1
        await rig.run(0)
        assert rig.talk.conversation == 2
        await rig.run()


async def test_a_cancelled_farewell_ends_no_conversation() -> None:
    async with conversation() as rig:
        await first_question(rig)
        await rig.ask("Elég!")
        await rig.run(100 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        assert rig.talk.history.started
        await rig.ask("Elég!")
        assert (await rig.run())[-1] == "turn_end:ok:sleep"
        assert not rig.talk.history.started


@pytest.mark.parametrize("stop", ["Stop!", "Állj!", "Csend!", "Elég volt!", "Hagyd abba!"])
async def test_a_stop_ends_the_listening_but_no_conversation(stop: str) -> None:
    async with conversation() as rig:
        play = "Játsszuk azt, hogy te vagy az autó, én a rendőr!"
        await rig.ask(play)
        await rig.run()
        await rig.ask(stop)
        assert (await rig.run())[-1] == "turn_end:ok:idle"
        assert rig.mouth.said[-1] == "Rendben." and len(rig.brain.prompts) == 1
        assert rig.talk.conversation == 0
        rig.greet()
        await rig.run()
        await rig.ask("Indulhatsz!")
        await rig.run()
        assert play in rig.brain.prompts[1].context


@pytest.mark.parametrize("how", ["greeting", "time", "farewell", "words"])
async def test_wordless_noise_is_counted_within_one_listening(how: str) -> None:
    async with conversation() as rig:
        while rig.talk.wordless < NO_SPEECH_SAMPLES * 3 // 4:
            await rig.ask("")
            assert (await rig.run(0))[-1] == "turn_end:empty:listen"
        if how == "greeting":
            rig.greet()
            await rig.run()
        elif how == "time":
            await rig.run(CONVERSATION_US)
        else:
            await rig.ask("Viszlát!" if how == "farewell" else "Mi az?")
            await rig.run()
        for _ in range(2):
            await rig.ask("")
            assert (await rig.run(0))[-1] == "turn_end:empty:listen"


async def test_long_speech_without_words_gets_another_try() -> None:
    async with conversation() as rig:
        for following in ("listen", "idle"):
            rig.listen()
            await rig.hear(9_000, voiced=True)
            await rig.hear(4_000)
            assert rig.wire.samples > NO_SPEECH_SAMPLES
            assert (await rig.run(0))[-1] == f"turn_end:empty:{following}"


async def test_two_thumps_leave_time_to_think() -> None:
    async with conversation() as rig:
        heard = 0
        for _ in range(2):
            rig.listen()
            await rig.hear(1_000)
            await rig.hear(120, voiced=True)
            await rig.hear(9_000)
            heard += rig.wire.samples
            assert heard < NO_SPEECH_SAMPLES
            assert (await rig.run(0))[-1] == "turn_end:empty:listen"


async def test_only_sound_that_was_played_keeps_a_conversation() -> None:
    """SV-069. Neither a report of nothing nor the end of a silent reply is activity."""
    async with conversation() as rig:
        await first_question(rig)
        await rig.run(60 * SECOND)
        before = rig.talk.activity.at
        assert before is not None
        rig.robot.playing = False
        rig.greet()
        await rig.run(200 * MS)
        rig.wire.progress(0)
        assert rig.talk.activity.at == before
        rig.wire.progress(480)
        heard = rig.clock.now
        assert rig.talk.activity.at == heard
        await rig.run(100 * MS)
        rig.wire.progress(480)
        assert rig.session.cancel(rig.fence, rig.wire.cancel(Cancel.TIMEOUT))
        await rig.run(0)
        assert rig.robot.flow[-1].startswith("cancel") and rig.talk.activity.at == heard


@pytest.mark.parametrize("played", [0, 480])
async def test_the_position_in_cancelled_counts_if_it_is_new(played: int) -> None:
    """SV-069. It arrives after the fence, when the reply has already unwound."""
    async with conversation() as rig:
        await first_question(rig)
        await rig.run(60 * SECOND)
        before = rig.talk.activity.at
        rig.robot.playing = False
        rig.greet()
        await rig.run(200 * MS)
        if played:
            ids = {"turn": rig.robot.device.turn.id, "stream": rig.streams}
            rig.robot.act("render", sid="s1", report=False, **ids)
        assert rig.session.cancel(rig.fence, rig.wire.cancel(Cancel.TIMEOUT))
        await rig.run(0)
        assert rig.talk.activity.at == (rig.clock.now if played else before)
