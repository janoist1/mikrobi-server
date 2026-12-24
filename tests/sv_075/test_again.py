"""Saying the last answer again: which sentences ask for it, and what is said then."""

import pytest

from mikrobi.dialogue.turn.again import TAIL, asks_again
from mikrobi.dialogue.turn.history import Spoken
from mikrobi.dialogue.turn.ports import GoOn
from mikrobi.language.hu.replies import NOTHING
from mikrobi.language.hu.requests import AGAIN
from mikrobi.tools.robot.speech import Volume, find, goes_on
from tests.sv_017.rig import MS, SECOND, Rig, conversation
from tests.sv_071.test_play import BED, HAT, PLAY, say

TELL = "Mesélj egy mesét!"


@pytest.mark.parametrize(
    "text",
    [
        "Mondd még egyszer!",
        "mondd még egyszer lassabban",
        "Nem értettem, ismételd meg!",
        "nem értettem ismételd meg légyszi",
        "Mit mondtál?",
        "Robi, mit mondtál az előbb?",
        "Bocsánat, mit mondtál? Nem hallottam.",
        "Mondd még egyszer egy kicsit halkabban, kérlek!",
        "Meg tudnád ismételni?",
        "Ismételd meg, amit mondtál!",
        "Hogy mondtad?",
        "Jó, de mondd újra!",
        "Mi? Mit mondtál?",
        "Ismételd!",
        "Jaj, mondd még egyszer!",
        "Mondd még egyszer, kérlek szépen!",
        "Mondd még egyszer, mert nem hallottam!",
        "Mondd még egyszer hangosabban és lassabban!",
    ],
)
def test_the_whole_sentence_asks_for_it(text: str) -> None:
    assert asks_again(text)


@pytest.mark.parametrize(
    "text",
    [
        "Mondd még egyszer a kapitány nevét!",
        "mondd még egyszer hogy hívják a rókát",
        "Mit mondtál a kapitányról?",
        "Mit mondtál, hány éves a Nap?",
        "Mit mondtál tegnap?",
        "Mit mondott a róka?",
        "Ne mondd még egyszer!",
        "Ne ismételd meg!",
        "Ismételd meg utánam: répa!",
        "Ismételd utánam: répa!",
        "Ne ismételd!",
        "Mi?",
        "Jaj!",
        "Mondd még egyszer, mert a bátyám nem hiszi el, hogy a pók állat!",
        "Mondd el még egyszer a mesét!",
        "Mondd el még egyszer!",
        "Még egyszer!",
        "Nem értettem.",
        "Nem hallottam.",
        "Lassabban!",
        "Hangosabban!",
        "Mondd!",
        "Egyszer mondd meg az igazat!",
        "",
    ],
)
def test_everything_else_is_for_the_others(text: str) -> None:
    assert not asks_again(text)


@pytest.mark.parametrize(
    ("text", "by"),
    [
        ("Mondd még egyszer hangosabban!", 20),
        ("Hangosabban! Mit mondtál?", 20),
        ("Nem hallottalak, kicsit hangosabban!", 10),
        ("ismételd meg halkabban", -20),
        ("Mondd még egyszer hangosabban és lassabban!", 20),
        ("Jaj, mondd még egyszer lassabban, de hangosabban, mert nem hallottam!", 20),
        ("Nem értettem, ismételd hangosabban!", 20),
    ],
)
def test_with_a_volume_both_count(text: str, by: int) -> None:
    assert find(text) == Volume(by=by) and goes_on(text) == AGAIN


def test_the_end_of_a_tale_is_made_of_whole_sentences() -> None:
    spoken = Spoken("")
    assert spoken.tail(10) == ""
    for at, (text, ends) in enumerate((("Egy.", True), ("Kettő,", False), ("három.", True))):
        spoken.say(at, text, ends)
    spoken.progress(5)
    spoken.close()
    assert spoken.tail(18) == "Egy. Kettő, három."
    assert spoken.tail(17) == spoken.tail(1) == "Kettő, három."
    spoken.say(5, "Négy", False)
    assert spoken.tail(4) == "Négy"


async def heard(rig: Rig, text: str, reply: str = "Jó.") -> str:
    """What the robot says to it."""
    before = len(rig.mouth.said)
    await say(rig, text, reply)
    return " ".join(rig.mouth.said[before:])


@pytest.mark.asyncio
async def test_the_last_answer_comes_again_word_for_word_without_the_model() -> None:
    async with conversation() as rig:
        assert await heard(rig, "Mit mondtál?") == NOTHING[0]
        assert rig.robot.flow[-1] == "turn_end:ok:listen"
        await say(rig, "Mi az a pók?", "Nyolc lába van; és hálót sző. Ügyes állat.")
        for ask in ("Mondd még egyszer!", "Mit mondtál?"):
            assert await heard(rig, ask) == "Nyolc lába van; és hálót sző. Ügyes állat."
            assert rig.mouth.styles[-1].rate == 0
        await heard(rig, "Mondd még egyszer lassabban!")
        assert rig.mouth.styles[-1].rate == -20
        await say(rig, "És a hangya?")
        assert rig.mouth.styles[-1].rate == 0, "only that one answer was slower"
        assert len(rig.brain.prompts) == 2
        context = rig.brain.prompts[1].context
        assert context.count("Kérdés:") == 1 and "Mondd" not in context


@pytest.mark.asyncio
async def test_only_what_was_heard_is_said_again() -> None:
    async with conversation() as rig:
        await say(rig, "Mi az a pók?", "Egy kis állat.")
        rig.brain.steps = ("Hat lába van. " + "Nagyon hosszú mondat ez itt. " * 9,)
        await rig.ask("És a hangya?")
        await rig.run(1_200 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert await heard(rig, "Mit mondtál?") == "Hat lába van."
        rig.brain.steps = (2 * SECOND, "Ezt senki nem hallja.")
        await rig.ask("És a légy?")
        await rig.run(SECOND)
        assert len(rig.brain.prompts) == 3
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert await heard(rig, "Mit mondtál?") == "Hat lába van."


@pytest.mark.asyncio
async def test_a_cut_repetition_changes_nothing() -> None:
    async with conversation() as rig:
        await say(rig, "Mi az a pók?", "Egy kis állat. Nyolc lába van.")
        await rig.ask("Mit mondtál?")
        await rig.run(900 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert await heard(rig, "Mit mondtál?") == "Egy kis állat. Nyolc lába van."


@pytest.mark.asyncio
async def test_a_tale_repeats_its_end_and_goes_on_where_it_was() -> None:
    tale = " ".join(f"A {number} fás erdőben járt a róka." for number in range(100, 140))
    async with conversation() as rig:
        rig.brain.steps = (tale,)
        await rig.ask(TELL)
        await rig.run(150 * SECOND)
        before = len(rig.mouth.said)
        await rig.ask("Nem értettem, ismételd meg!")
        await rig.run(60 * SECOND)
        part = " ".join(rig.mouth.said[before:])
        assert tale.endswith(part) and TAIL - 60 < len(part) <= TAIL
        style = rig.mouth.styles[-1]
        assert style.rate == -12, "the voice of the tale"
        await say(rig, "Folytasd!", "Vége.")
        assert len(rig.brain.prompts) == 2 and rig.brain.prompts[1].tale
        assert rig.brain.prompts[1].note.count("A 139 fás") == 1


@pytest.mark.asyncio
async def test_a_quiz_repeats_its_question() -> None:
    hint = "Majdnem! Hidegben hordod. [[találós|Fejen ül, mi az?|sapka|nyitott]]"
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        await say(rig, "Kalap!", hint)
        assert await heard(rig, "Mit mondtál?") == "Fejen ül, de nem madár. Mi az?"
        assert len(rig.brain.prompts) == 2 and rig.talk.modes.game.running
        await say(rig, "Mondd még egyszer a szabályt!", hint)
        assert len(rig.brain.prompts) == 3, "a question of the child is answered"
        await say(rig, "Sapka!", BED)
        assert "«sapka»" in rig.brain.prompts[3].note
        assert await heard(rig, "Mit mondtál?") == "Ügyes! Négy lába van, mégsem jár. Mi az?"
        rig.brain.steps = ("Nem az. " + "Gondolj a szobádra, ahol alszol. " * 5,)
        await rig.ask("Szék!")
        await rig.run(900 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert await heard(rig, "Mit mondtál?") == "Nem az.", "what was heard after the question"
        result = await heard(rig, "Elég!")
        assert "játék vége" in result and await heard(rig, "Mit mondtál?") == result


@pytest.mark.asyncio
@pytest.mark.parametrize("asks", ["Mennyi az akkud?", "Hány óra van?"])
async def test_in_a_quiz_the_answer_to_something_else_comes_again_as_it_was(asks: str) -> None:
    async def told() -> str:
        return "Húsz százalék."

    async with conversation() as rig:
        rig.talk.command = lambda text: told() if "akku" in text else None
        await say(rig, PLAY, HAT)
        answer = await heard(rig, asks, "Fél hat.")
        assert await heard(rig, "Mit mondtál?") == answer
        assert rig.talk.modes.game.running


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["after", "while it plays"])
async def test_a_forgotten_riddle_is_not_repeated_but_stays_open(when: str) -> None:
    async with conversation() as rig:
        if when == "after":
            await say(rig, PLAY, HAT)
        else:
            rig.brain.steps = (HAT,)
            await rig.ask(PLAY)
            await rig.run(900 * MS)
            assert rig.mouth.said
        rig.talk.forget()
        await rig.run()
        assert rig.talk.modes.game.running
        assert await heard(rig, "Mit mondtál?") == NOTHING[0]
        await say(rig, "Sapka!", BED)
        assert "«sapka»" in rig.brain.prompts[-1].note
        assert "Négy lába" in await heard(rig, "Mit mondtál?")


@pytest.mark.asyncio
async def test_a_command_can_be_said_again_but_no_confirmation() -> None:
    async def told() -> str:
        return "Az akkum húsz százalékon áll."

    async def louder(question: str) -> GoOn:
        return GoOn(question, "Rendben, hetven százalék.")

    def command(text: str):  # type: ignore[no-untyped-def]
        if "akku" in text:
            return told()
        return louder(goes_on(text)) if "angosabban" in text else None

    async with conversation() as rig:
        rig.talk.command = command
        assert "hetven" in await heard(rig, "Mondd még egyszer hangosabban!"), "there is nothing"
        battery = await heard(rig, "Mennyi az akkud?")
        assert "hetven" in await heard(rig, "Hangosabban!")
        await heard(rig, "Lassabban!")
        assert await heard(rig, "Mit mondtál?") == battery
        assert await heard(rig, "Mondd még egyszer hangosabban!") == battery
        assert rig.brain.prompts == []


@pytest.mark.asyncio
async def test_a_conversation_that_is_over_or_forgotten_is_not_repeated() -> None:
    async with conversation() as rig:
        await say(rig, "Mi az a pók?", "Egy kis állat.")
        rig.talk.forget()
        assert await heard(rig, "Mit mondtál?") == NOTHING[0]
        await say(rig, "Mi az a pók?", "Egy kis állat.")
        await rig.run(121 * SECOND)
        assert await heard(rig, "Mit mondtál?") == NOTHING[0]


@pytest.mark.asyncio
async def test_an_apology_is_an_answer_too() -> None:
    async with conversation() as rig:
        await say(rig, "Mi az a pók?", "Egy kis állat.")
        sorry = await heard(rig, "És a hangya?", "")
        assert sorry and await heard(rig, "Mit mondtál?") == sorry
