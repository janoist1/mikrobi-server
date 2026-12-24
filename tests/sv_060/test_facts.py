"""Facts: kept, changed, told to the model, and gone for good."""

from pathlib import Path

import pytest

from mikrobi.dialogue.prompt import json_bytes
from mikrobi.language.hu.memory import FACTS, NOTES
from mikrobi.memory.context.family import (
    BLOCK_BYTES,
    FACT_CHARS,
    FACTS_BYTES,
    Context,
    Forgotten,
    Rejected,
)
from mikrobi.memory.context.statements import says
from mikrobi.storage.store import FILE, StorageError
from tests.sv_060.home import DAY, ONE, OTHER, TWO, Home, Model

DINO = "Zoé szereti a dínókat"


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path / "data")


@pytest.mark.asyncio
async def test_a_fact_belongs_to_the_household_and_stays(home: Home) -> None:
    async with home.start() as run:
        assert run.ours.block(ONE) == ""
        assert await run.ours.add(f"  {DINO}. ") == (True, DINO)
        assert await run.ours.add("zoe szereti a dinokat!") == (False, "zoe szereti a dinokat")
        assert run.ours.block(ONE) == run.ours.block(TWO) == f"{FACTS}\n- ma: {DINO}"
        assert run.others.facts == [] and run.others.block(OTHER) == ""
    async with home.start() as run:
        ((fact,), others) = run.ours.facts, run.others.facts
        assert fact.text == DINO and others == [] and repr(fact) == "Fact(redacted)"
        assert not await run.others.delete_fact(fact.n)
        assert not await run.others.change(fact.n, "más")
        assert await run.ours.change(fact.n, "Zoé a sárkányokat szereti")
        assert run.ours.block(ONE) == f"{FACTS}\n- ma: Zoé a sárkányokat szereti"
        assert await run.ours.delete_fact(fact.n) and not await run.ours.delete_fact(fact.n)
        assert run.ours.block(ONE) == ""
    async with home.start() as run:
        assert run.ours.facts == []


@pytest.mark.asyncio
async def test_a_context_refuses_a_robot_of_another_household(home: Home) -> None:
    async with home.start() as run:
        with pytest.raises(ValueError, match="another household"):
            Context(run.store, "h1", run.memories, run.asked["h1"])


@pytest.mark.asyncio
async def test_every_fact_fits_into_every_prompt(home: Home) -> None:
    async with home.start() as run:
        for text, reason in (("...", "EMPTY"), ("a" * (FACT_CHARS + 1), "LONG")):
            with pytest.raises(Rejected, match=reason):
                await run.ours.add(text)
        with pytest.raises(Rejected, match="FULL"):
            for number in range(100):
                await run.ours.add(f'{number} "idézet" és ő\nis')
        assert len(run.ours.facts) > 10
        with pytest.raises(Rejected, match="FULL"):
            await run.ours.change(run.ours.facts[0].n, "ű" * FACT_CHARS)
        block = run.ours.block(ONE)
        assert json_bytes(block) <= FACTS_BYTES
        assert all(fact.text in block and "\n" not in fact.text for fact in run.ours.facts)


@pytest.mark.asyncio
async def test_the_notes_get_the_rest_of_the_room(home: Home) -> None:
    async with home.start() as run:
        for day in range(12):
            run.say(str(day), "Mi újság?")
            home.later(1)
            assert await run.ours.digest(Model(*(f"{day}/{n} " + "ő" * 40 for n in range(8))))
        await run.ours.add(DINO)
        block = run.ours.block(ONE)
        assert BLOCK_BYTES - 150 < json_bytes(block) <= BLOCK_BYTES
        facts, notes = block.split(f"\n{NOTES}\n")
        assert facts == f"{FACTS}\n- ma: {DINO}"
        told = [line.split(" ő")[0] for line in notes.splitlines()]
        assert told[0] == "- 12 napja: 0/0" and "- tegnap: 11/1" in told
        assert all(any(f": {day}/0" in line for line in told) for day in range(12))
        small = run.ours.block(ONE, 1_500)
        assert facts in small and json_bytes(small) <= 750, "half is for what was said just now"
        assert run.ours.block(ONE, json_bytes(facts)) == facts
        assert run.ours.block(ONE, json_bytes(facts) - 1) == ""
        home.later(30)
        await run.ours.load()
        assert NOTES not in run.ours.block(ONE), "too long ago"
        assert len(await run.notes()) == 96


def test_when_two_texts_say_the_same() -> None:
    assert says("Tudod, a dinókat nagyon szereti ám Zoé!", DINO)
    assert says("Mondtam Zoé, szeretem a dínókat", DINO)
    assert not says("Zoénál holnap", "Zoé hol"), "short words are whole"
    assert not says("Zoé szereti a spenótot", DINO)
    assert not says("", DINO) and not says(DINO, "az a") and not says(DINO, "")


@pytest.mark.asyncio
async def test_a_deleted_fact_comes_back_from_nowhere(home: Home) -> None:
    """Not from the turns that say it, nor from the digest that was made or will be made of them."""
    async with home.start() as run:
        run.say("a", "Zoé nagyon szereti a dinókat.")
        run.say("b", "Holnap megyünk az állatkertbe.")
        run.say("c", "Zoé szereti a dínókat", place=TWO)
        run.say("d", "Zoé szereti a dínókat", place=OTHER)
        home.later(5)
        run.say("e", "Mit szeret Zoé?", "Zoé a dínókat szereti.")
        run.say("f", "Mit szeret a macska?")
        await run.ours.add(DINO)
        model = Model()
        while await run.ours.digest(model):
            pass
        assert len(model.asked) == 2
        assert await run.notes() == [(DAY, "Holnap megyünk az állatkertbe.")], "facts are known"
    async with home.start() as run:
        (fact,) = run.ours.facts
        assert await run.ours.delete_fact(fact.n)
        assert await run.turns() == ["b", "f"] and await run.turns(TWO) == []
        assert await run.turns(OTHER) == ["d"]
        assert [question for question, _ in run.memories[ONE].recent()] == ["Mit szeret a macska?"]
        assert run.ours.block(ONE) == "" and await run.notes() == []
        assert await run.ours.digest(model)
        assert model.asked[-1] == (ONE, "Család: Holnap megyünk az állatkertbe.\nRobot: Értem.")
        home.later(1)
        while await run.ours.digest(model):
            pass
        assert "nók" not in run.ours.block(ONE) and "állatkert" in run.ours.block(ONE)
        await run.others.delete_everything()
    assert DINO.encode() not in (home.folder / FILE).read_bytes()


@pytest.mark.asyncio
async def test_a_note_that_says_it_goes_too(home: Home) -> None:
    async with home.start() as run:
        run.say("a", "A húgomnak dínós a kedvenc pólója.")
        home.later(1)
        await run.ours.digest(Model("Zoé szereti a dínókat.", "Zoé pólót kapott."))
        assert await run.ours.forget(DINO) is Forgotten.UNKNOWN, "only a note says it"
        await run.ours.add(DINO)
        assert await run.ours.forget(DINO) is Forgotten.DONE
        assert await run.notes() == [(DAY, "Zoé pólót kapott.")]
        assert "dínó" not in run.ours.block(ONE)
        assert await run.ours.forget(DINO) is Forgotten.UNKNOWN


@pytest.mark.asyncio
async def test_forgetting_takes_only_what_was_meant(home: Home) -> None:
    async with home.start() as run:
        texts = [DINO, "Zoé nem szereti a spenótot", "Zoé hatéves", "Zoé", "Zoé szereti a macskát"]
        for text in texts:
            await run.ours.add(text)
        run.say("a", "Zoé itt van.")
        for unclear in ("a dínókat", "Zoé szereti"):
            assert await run.ours.forget(unclear) is Forgotten.UNCLEAR
        assert await run.ours.forget("ez az") is Forgotten.UNKNOWN
        assert await run.ours.forget("Zoé szereti a spenótot") is Forgotten.UNKNOWN
        assert [fact.text for fact in run.ours.facts] == texts
        assert await run.ours.forget("Zoé") is Forgotten.DONE, "the very words of one fact"
        assert await run.turns() == ["a"], "one word is no statement"
        assert await run.ours.forget("Zoé nagyon szereti a dínókat") is Forgotten.DONE
        assert [fact.text for fact in run.ours.facts] == [*texts[1:3], texts[4]]


@pytest.mark.asyncio
async def test_a_delete_that_fails_leaves_the_fact_listed(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with home.start() as run:
        await run.ours.add(DINO)
        run.say("a", DINO)

        async def full(*_: object) -> bool:
            raise StorageError("SQLITE_FULL")

        with monkeypatch.context() as patch:
            patch.setattr(run.memories[TWO], "delete_saying", full)
            with pytest.raises(StorageError):
                await run.ours.forget(DINO)
        assert len(run.ours.facts) == 1
        assert await run.ours.forget(DINO) is Forgotten.DONE and run.ours.facts == []
