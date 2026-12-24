"""Tales in a conversation on virtual time."""

import pytest

from mikrobi.dialogue.story.tale import TALE
from mikrobi.dialogue.story.tempo import SLOWER
from mikrobi.dialogue.turn.history import json_bytes
from mikrobi.dialogue.turn.turn import TEXT_BYTES
from mikrobi.providers.tts.text import Style
from tests.sv_017.doubles import CHAR_SAMPLES
from tests.sv_017.rig import SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio
TELL = "Mesélj egy mesét!"
SLOW = Style(-12)


def played(rig: Rig) -> list[str]:
    """The roles of the streams of the latest turn."""
    return [step.split(":")[1] for step in rig.robot.flow if step.startswith("media_begin")]


async def test_a_tale_has_its_own_kind_voice_and_length() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Volt egy róka. Elindult.",)
        await rig.ask(TELL)
        await rig.run()
        (prompt,) = rig.brain.prompts
        assert prompt.tale and prompt.note == TALE and prompt.text == TELL
        assert played(rig) == ["story"] and set(rig.mouth.styles) == {SLOW}
        await rig.ask("Hány lába van a póknak?")
        await rig.run()
        assert not rig.brain.prompts[1].tale and rig.brain.prompts[1].note == ""
        assert played(rig) == ["answer"] and rig.mouth.styles[-1] == Style()
        assert "Volt egy róka." in rig.brain.prompts[1].context


async def test_four_minutes_fit_into_one_turn() -> None:
    sentence = "A kis róka ment, mendegélt az erdőben, és nézte a csillagokat."
    count = 240 * 24_000 // (len(sentence) * CHAR_SAMPLES + 36_000) + 1
    async with conversation() as rig:
        rig.brain.steps = tuple(f"{sentence} " for _ in range(count))
        await rig.ask(TELL)
        started = rig.clock.now
        await rig.run(300 * SECOND)
        assert rig.robot.flow[-1] == "turn_end:ok:listen" and rig.errors == []
        ((_, answer),) = rig.talk.history.exchanges()
        assert answer.count(sentence) == count
        assert rig.clock.now - started >= 240 * SECOND
        rig.brain.steps = ("Vége.",)
        await rig.ask("Folytasd!")
        await rig.run()
        note, context = rig.brain.prompts[1].note, rig.brain.prompts[1].context
        assert json_bytes(note) + json_bytes(context) + json_bytes("Folytasd!") <= TEXT_BYTES + 2
        assert "[…]" in note


async def test_go_on_starts_after_what_was_really_played() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Volt egy róka. Elindult az erdőbe. Talált egy almát.",)
        await rig.ask(TELL)
        await rig.clock.advance(20 * CHAR_SAMPLES * SECOND // 24_000)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        rig.brain.steps = ("Elindult az erdőbe.",)
        await rig.ask("Folytasd!")
        await rig.run()
        prompt = rig.brain.prompts[1]
        assert prompt.tale and "«Volt egy róka.»" in prompt.note
        assert rig.mouth.styles[-1] == SLOW


@pytest.mark.parametrize(
    "ms,heard", [(600, ""), (800, "Volt egy róka."), (2_100, "Volt egy róka.")]
)
async def test_a_sentence_is_heard_before_its_pause(ms: int, heard: str) -> None:
    """It takes 0.7 s, and then 1.5 s are silent."""
    async with conversation() as rig:
        rig.brain.steps = ("Volt egy róka. Elindult az erdőbe.",)
        await rig.ask(TELL)
        await rig.clock.advance(ms * 1_000)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert "".join(answer for _, answer in rig.talk.history.exchanges()) == heard
        await rig.ask("Folytasd!")
        await rig.run()
        assert rig.brain.prompts[-1].tale == bool(heard)


async def test_only_sentences_of_a_tale_are_followed_by_silence() -> None:
    async with conversation() as rig:
        for question, silence in ((TELL, 36_000), ("Hány lába van a póknak?", 0)):
            rig.brain.steps = ("Egy, kettő; három. Négy.",)
            await rig.ask(question)
            await rig.run()
            words = sum(map(len, rig.mouth.said)) * CHAR_SAMPLES
            played = rig.robot.played("story" if silence else "answer")
            assert played == [words + silence], "none after the last one"
            rig.mouth.said.clear()


async def test_tempo_alone_needs_no_model() -> None:
    async with conversation() as rig:
        await rig.ask("Hány lába van a póknak?")
        await rig.run()
        await rig.ask("Lassabban!")
        await rig.run()
        assert len(rig.brain.prompts) == 1
        assert rig.mouth.said[-1] in SLOWER and rig.mouth.styles[-1] == Style(-10)
        await rig.ask("Mi az a pók?")
        await rig.run()
        assert rig.mouth.styles[-1] == Style(-10)
        assert "Lassabban" not in rig.brain.prompts[1].context


async def test_tempo_after_a_tale_goes_on_with_it() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Volt egy róka.",)
        await rig.ask(TELL)
        await rig.run()
        await rig.ask("Lassabban!")
        await rig.run()
        assert rig.brain.prompts[1].tale and rig.mouth.styles[-1] == Style(-22)


async def test_tempo_ends_with_the_conversation() -> None:
    async with conversation() as rig:
        await rig.ask("Lassabban!")
        await rig.run()
        await rig.ask("Szia, jó éjt!")
        await rig.run()
        await rig.ask("Mi az a pók?")
        await rig.run()
        assert rig.mouth.styles[-1] == Style()


async def test_a_filler_before_a_tale_has_no_pause() -> None:
    async with conversation() as rig:
        rig.brain.steps = (4 * SECOND, "Volt egy róka.")
        await rig.ask(TELL)
        await rig.run()
        assert len(rig.mouth.fillers) == 1 and rig.mouth.styles == [Style(), SLOW]


async def test_two_conversations_have_their_own_tempo() -> None:
    async with conversation() as one, conversation() as other:
        await one.ask("Lassabban!")
        await one.run()
        await other.ask("Mi az a pók?")
        await other.run()
        assert other.mouth.styles[-1] == Style()
