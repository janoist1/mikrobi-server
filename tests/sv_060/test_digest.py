"""The notes of a finished day: once, bounded, and never of what was deleted."""

import asyncio
from pathlib import Path

import pytest

from mikrobi.dialogue.prompt import json_bytes
from mikrobi.memory.context.digest import (
    ATTEMPTS,
    MADE_DAYS,
    NOTE_CHARS,
    NOTES,
    SYSTEM,
    TEXT_BYTES,
    DigestError,
    Refused,
    parsed,
    transcript,
)
from mikrobi.memory.history.memory import SpokenTurn
from mikrobi.storage.store import Place
from tests.sv_060.home import DAY, ONE, OTHER, TWO, Home, Model

pytestmark = pytest.mark.asyncio


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path / "data")


async def test_a_finished_day_is_paid_for_once(home: Home) -> None:
    model = Model()
    async with home.start() as run:
        run.say("a", "Holnap megyünk az állatkertbe.")
        run.say("x", "Titok a másik házban.", place=OTHER)
        assert not await run.ours.digest(model), "the day is not over"
        home.later(1)
        assert await run.ours.digest(model) and not await run.ours.digest(model)
        assert "- tegnap: Holnap megyünk" in run.ours.block(ONE)
        assert run.ours.block(TWO) == "", "it did not hear this"
        assert run.ours.facts == [], "what the model writes is no fact"
    async with home.start() as run:
        assert not await run.ours.digest(model)
        assert "- tegnap: Holnap megyünk" in run.ours.block(ONE)
        assert await run.notes(OTHER) == []
    assert [place for place, _ in model.asked] == [ONE]


async def test_a_device_that_was_switched_is_no_memory() -> None:
    assert "lámpát, fűtést vagy más eszközt" in SYSTEM


async def test_the_day_of_the_household_decides(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "Jó éjt!")
        home.now = home.now.replace(hour=22, minute=59)
        assert not await run.ours.digest(Model())
        home.now = home.now.replace(hour=23, minute=0)
        assert await run.ours.digest(Model())


async def test_an_interrupted_digest_is_made_again(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "Az első.")
        home.later(1)
        run.say("b", "A második.")
        home.later(1)
        assert await run.ours.digest(Model())

        async def hangs(place: Place, rules: str, text: str) -> str:
            await asyncio.Event().wait()
            return ""

        task = asyncio.create_task(run.ours.digest(hangs))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.wait({task})
        assert task.cancelled()
    model = Model()
    async with home.start() as run:
        assert await run.ours.digest(model) and not await run.ours.digest(model)
        assert [day for day, _ in await run.notes()] == [DAY, "2030-03-02"]
    assert [text for _, text in model.asked] == ["Család: Az első.\nRobot: Értem."]


async def test_a_day_that_keeps_failing_is_given_up(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "Valami.")
        home.later(1)

        async def refuses(place: Place, rules: str, text: str) -> str:
            raise Refused

        for _ in range(ATTEMPTS + 1):  # Costs nothing, so it does not count.
            with pytest.raises(Refused):
                await run.ours.digest(refuses)
        chatty = Model()
        chatty.lines = ("",)
        for _ in range(ATTEMPTS):
            with pytest.raises(DigestError):
                await run.ours.digest(chatty)
        assert not await run.ours.digest(chatty) and len(chatty.asked) == ATTEMPTS
        assert await run.ours.again(ONE, DAY)
        assert await run.ours.digest(Model()) and await run.notes() == [(DAY, "Valami.")]


async def test_a_day_is_made_anew_on_request(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "Valami.")
        assert not await run.ours.again(ONE, DAY), "still today"
        home.later(1)
        await run.ours.digest(Model("Régi."))
        home.later(MADE_DAYS + 5)
        assert not await run.ours.again(ONE, "2030-03-02"), "nothing was said"
        assert not await run.ours.again(TWO, DAY) and not await run.others.again(OTHER, DAY)
        assert await run.ours.again(ONE, DAY)
        assert await run.notes() == [(DAY, "Régi.")], "until there are new ones"
        assert await run.ours.digest(Model("Új."))
        assert await run.notes() == [(DAY, "Új.")]


async def test_old_days_are_left_alone(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "Rég.")
        home.later(MADE_DAYS + 1)
        assert not await run.ours.digest(Model())


@pytest.mark.parametrize("age", [1, 5])
@pytest.mark.parametrize("what", ["turn", "day", "everything"])
async def test_a_deletion_reaches_the_digest(home: Home, what: str, age: int) -> None:
    async with home.start() as run:
        run.say("a", "Titkos dolog.")
        run.say("b", "Másik dolog.")
        run.say("o", "Titkos dolog.", place=OTHER)
        home.later(1)
        model = Model()
        await run.ours.digest(model)
        await run.others.digest(model)
        home.later(age)
    async with home.start() as run:
        if what == "turn":
            assert not await run.ours.delete_turn(ONE, DAY, "c")
            assert len(await run.notes()) == 2
            assert await run.ours.delete_turn(ONE, DAY, "a")
        elif what == "day":
            await run.ours.delete_day(ONE, DAY)
        else:
            await run.ours.add("Zoé hatéves")
            await run.ours.delete_everything()
        assert run.ours.block(ONE) == "" and await run.notes() == []
        assert await run.notes(OTHER) == [(DAY, "Titkos dolog.")]
        assert await run.ours.digest(model) == (what == "turn")
    async with home.start() as run:
        assert await run.notes() == ([(DAY, "Másik dolog.")] if what == "turn" else [])
        assert run.ours.facts == []


async def test_a_deletion_while_the_model_writes(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "Titkos dolog.")
        run.say("b", "Másik dolog.")
        home.later(1)
        model = Model()

        async def slow(place: Place, rules: str, text: str) -> str:
            assert await run.ours.delete_turn(ONE, DAY, "a")
            return await model(place, rules, text)

        assert await run.ours.digest(slow)
        assert "Titkos" in model.asked[0][1] and await run.notes() == []
        assert await run.ours.digest(model)
        assert await run.notes() == [(DAY, "Másik dolog.")]


async def test_a_deleted_note_stays_deleted(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "Valami.")
        home.later(1)
        await run.ours.digest(Model("Egy.", "Kettő."))
        (first, _) = await run.ours.notes(ONE)
        assert not await run.others.delete_note(OTHER, first.n)
        assert await run.ours.delete_note(ONE, first.n)
        assert not await run.ours.delete_note(ONE, first.n)
        assert not await run.ours.digest(Model())
        assert "Egy." not in run.ours.block(ONE) and "Kettő." in run.ours.block(ONE)


async def test_at_most_eight_short_notes(home: Home) -> None:
    assert parsed("Íme:\n- Egy.\n-  Két  szó.\n* más\n- Egy.\n- \n") == ["Egy.", "Két szó."]
    assert parsed("NINCS.\n") == []
    assert parsed(f"- {'a' * NOTE_CHARS}\n- {'b' * (NOTE_CHARS + 1)}") == ["a" * NOTE_CHARS]
    for useless in ("", "Nem tudok segíteni.", f"- {'b' * (NOTE_CHARS + 1)}"):
        with pytest.raises(DigestError):
            parsed(useless)
    async with home.start() as run:
        run.say("a", "Valami.")
        home.later(1)
        await run.ours.digest(Model(*map(str, range(NOTES + 3))))
        assert [text for _, text in await run.notes()] == [str(n) for n in range(NOTES)]


async def test_the_latest_words_fit_into_one_request() -> None:
    turns = [SpokenTurn(str(n), 0, f'{n} "ű"\n' * 90, "ő" * 900) for n in range(40)]
    text = transcript([*turns, SpokenTurn("last", 0, "Vége?", "")])
    assert text.endswith("Család: Vége?") and "39 " in text and "Család: 0 " not in text
    assert TEXT_BYTES - 1_500 < json_bytes(text) <= TEXT_BYTES
    assert json_bytes(SYSTEM) + TEXT_BYTES < 5_800
