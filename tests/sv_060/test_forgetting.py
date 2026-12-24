"""What "felejtsd el" may take, and that nothing of it is left then."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mikrobi.dialogue.prompt import Prompt
from mikrobi.memory.context.commands import FORGOTTEN, commands
from mikrobi.memory.context.digest import MADE_DAYS
from mikrobi.memory.context.family import Forgotten
from mikrobi.storage.store import Place, Rows
from tests.integration.v1.rig import Tls, lab
from tests.integration.v1.test_talk import again, scripted, turn
from tests.sv_060.home import DAY, ONE, TWO, Home, Model, Started
from tests.sv_060.sentences import VAGUE
from tests.sv_060.test_server import DROP, KEEP
from tests.sv_071.test_play import HAT, PLAY

pytestmark = pytest.mark.asyncio
DARK = "Zoé fél a sötétben"
TALE = (
    "Volt egyszer egy kis róka, aki az erdő szélén lakott. Holnap jön a tél, mondta a mama, és jó "
    "lenne fát gyűjteni. A róka kérdezte: hol találok? Szeretem a mesét, felelte a bagoly, itt "
    "vagyok a fán. Zoé nevetett. A pók fél valamitől. Sötétben mentek haza, és volt egy kutya is."
)
TALKS = (
    ("Mesélj egy rókáról!", TALE),
    ("Milyen idő lesz holnap?", "Holnap napos idő jön, itt jó idő volt ma is."),
    ("Kértem egy mesét, hol van?", "Itt is van a mese. Zoé kérte?"),
    ("Mit mondtam az előbb?", "Azt mondtad, hogy éhes vagy."),
)


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path / "data")


async def weeks(home: Home, run: Started, days: int = 12) -> None:
    for day in range(days):
        for number, (question, answer) in enumerate(TALKS):
            run.say(f"{day}/{number}", question, answer)
        home.later(1)
        await run.ours.digest(Model("Állatkertbe készülnek."))


async def test_vague_words_take_nothing(home: Home) -> None:
    async with home.start() as run:
        await weeks(home, run)
        before = await run.turns(), await run.notes()
        for text in (*VAGUE, DARK):
            assert await run.ours.forget(text) is Forgotten.UNKNOWN, text
        assert (await run.turns(), await run.notes()) == before
        assert not await run.ours.digest(Model()), "nothing is paid for again"


@pytest.mark.parametrize("times,done", [(1, True), (3, True), (4, False)])
async def test_a_few_turns_of_two_days_go_without_a_fact(
    home: Home, times: int, done: bool
) -> None:
    async with home.start() as run:
        await weeks(home, run)
        for number in range(times):
            run.say(f"dark{number}", f"{DARK}.", place=ONE if number % 2 else TWO)
        home.later(1)
        result = await run.ours.forget(DARK)
        assert result is (Forgotten.DONE if done else Forgotten.UNKNOWN)
        left = [id for place in (ONE, TWO) for id in await run.turns(place) if "dark" in id]
        assert len(left) == (0 if done else times)
        assert len(await run.turns()) >= 4 * 12


@pytest.mark.parametrize("older", ["turn", "note"])
async def test_nothing_goes_if_something_older_would_stay(home: Home, older: str) -> None:
    """Or the robot would say that it has forgotten what it still tells."""
    async with home.start() as run:
        run.say("old", f"{DARK}." if older == "turn" else "Este sírt.")
        home.later(1)
        await run.ours.digest(Model(f"{DARK}."))
        home.later(3)
        run.say("new", f"{DARK}.")
        assert await run.ours.forget(DARK) is Forgotten.UNKNOWN
        assert await run.turns() == ["old", "new"] and len(await run.notes()) == 1


async def test_a_fact_takes_what_says_the_order_or_the_fact(home: Home) -> None:
    async with home.start() as run:
        await run.ours.add(f"{DARK} és a pókoktól")
        run.say("a", f"{DARK}.")
        run.say("b", "Mi az?", "Zoé fél a pókoktól és a sötétben is.")
        run.say("c", "Zoé pókot látott.")
        home.later(1)
        await run.ours.digest(Model(f"{DARK}."))
        assert await run.ours.forget(DARK) is Forgotten.DONE
        assert await run.turns() == ["c"] and await run.notes() == []
        assert run.ours.block(ONE) == "" and "sötét" not in str(run.memories[ONE].recent())


async def test_a_tale_is_not_a_sentence(home: Home) -> None:
    async with home.start() as run:
        await run.ours.add(DARK)
        run.say("tale", "Mesélj egy rókáról!", TALE)
        run.say("said", "Miért?", f"Azért, mert {DARK}. Ne félj!")
        assert await run.ours.forget(DARK) is Forgotten.DONE
        assert await run.turns() == ["tale"]


async def test_old_days_are_not_paid_for_again(home: Home) -> None:
    async with home.start() as run:
        for id in ("old", "new"):
            run.say(id, f"{DARK}.")
            run.say(f"{id}2", "Másról.")
            home.later(1)
            await run.ours.digest(Model())
            home.later(MADE_DAYS if id == "old" else 0)
        await run.ours.add(DARK)
        assert await run.ours.forget(DARK) is Forgotten.DONE
        model = Model()
        while await run.ours.digest(model):
            pass
        assert len(model.asked) == 1 and "Másról" in model.asked[0][1]
        assert [day for day, _ in await run.notes()] != [DAY]


@pytest.mark.parametrize("step", range(1, 9))
@pytest.mark.parametrize("breaks", [False, True])
async def test_a_delete_cut_off_at_any_step_leaves_no_half(
    home: Home, step: int, breaks: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with home.start() as run:
        await run.ours.add(DARK)
        run.say("a", f"{DARK}.")
        original, steps, dropped = run.store.run, 0, 0
        task: asyncio.Task[str]

        def forgot() -> None:
            nonlocal dropped
            dropped += 1

        async def cut[T](place: Place, work: Callable[[Rows], T]) -> T:
            nonlocal steps
            steps += 1
            if steps == step:
                if breaks:
                    raise OSError
                asyncio.get_running_loop().call_soon(task.cancel)
            return await original(place, work)

        work = commands(run.ours, forgot)(f"Felejtsd el, hogy {DARK}!")
        assert work is not None
        with monkeypatch.context() as patch:
            patch.setattr(run.store, "run", cut)
            task = asyncio.create_task(work)
            await asyncio.wait({task})
            await run.ours.settled()
        listed = [fact.text for fact in run.ours.facts]
        disk = await original(
            Place("h1", "*"), lambda rows: [str(t) for (t,) in rows.select("facts", "text")]
        )
        if breaks and steps >= step:
            assert disk == [DARK] or dropped
        else:
            assert disk == listed == [] and dropped, "a cancelled turn ends the delete all the same"
            assert await run.turns() == []
        await run.ours.load()
        assert await run.ours.forget(DARK) in (Forgotten.DONE, Forgotten.UNKNOWN)
        assert await run.turns() == [] and run.ours.facts == []


async def test_a_cancelled_order_to_remember_is_kept_everywhere(home: Home) -> None:
    async with home.start() as run:
        task = asyncio.create_task(run.ours.add(DARK))
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait({task})
        await run.ours.settled()
        listed = [fact.text for fact in run.ours.facts]
    async with home.start() as run:
        assert [fact.text for fact in run.ours.facts] == listed


@pytest.mark.parametrize("what", ["fact", "note", "turn"])
async def test_a_digest_in_flight_is_dropped(home: Home, what: str) -> None:
    """The model may have put together what no single turn says."""
    async with home.start() as run:
        await run.ours.add(DARK)
        run.say("a", "Zoé este sír.", "Miért?")
        run.say("b", "Mert fél a sötétben.")
        run.say("c", "Egy.", place=TWO)
        home.later(1)

        async def slow(place: Place, rules: str, text: str) -> str:
            if what == "fact":
                assert await run.ours.forget(DARK) is Forgotten.DONE
            elif what == "note":
                await run.ours.delete_note(TWO, 1)
            else:
                await run.ours.delete_turn(TWO, DAY, "c")
            return f"- {DARK} este."

        await run.ours.digest(slow)
        assert await run.notes() == []
        assert await run.ours.digest(Model("Más."))
        assert await run.notes() == [(DAY, "Más.")]


async def test_a_fact_has_the_day_it_was_told(home: Home) -> None:
    async with home.start() as run:
        await run.ours.add("holnap megyünk az állatkertbe")
        assert "- ma: holnap megyünk" in run.ours.block(ONE)
        home.later(1)
        assert "- tegnap: holnap megyünk" in run.ours.block(ONE)
        home.later(8)
    async with home.start() as run:
        (fact,) = run.ours.facts
        await run.ours.change(fact.n, "holnap megyünk a vidámparkba")
        assert "- 9 napja: holnap megyünk a vidámparkba" in run.ours.block(ONE)
        assert run.ours.facts[0].day == DAY


# The whole server


@pytest.mark.parametrize("missed", ["turn_end", "nothing"])
async def test_nothing_older_comes_back_with_a_reconnect(
    missed: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The device offers the turn before the order if it has not seen the end of this one."""
    prompts: list[Prompt] = []
    secret = "Zoé szereti a dínókat, tudtad?"
    said = scripted(prompts, KEEP, PLAY, secret, DROP, "Sapka!", reply=(HAT,))
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        for _ in range(3):
            await turn(room, robot)
        if missed == "turn_end":
            take = robot._take

            def deaf(message: dict[str, Any]) -> None:
                if message["type"] != "turn_end":
                    take(message)

            monkeypatch.setattr(robot, "_take", deaf)
            await room.ask(robot, "manual")
            home = room.listener.shared.families
            await room.until(lambda: not any(c.facts for c in home._contexts.values()))
            await room.run(3_000_000)
            monkeypatch.setattr(robot, "_take", take)
        else:
            await turn(room, robot)
        assert await again(room, robot) == "context"
        await turn(room, robot)
        last = prompts[-1]
        assert last.text == "Sapka!" and "dínó" not in last.context
        assert "«sapka»" in last.note, "the riddle is still open"


async def test_a_wrong_order_is_told_how_and_is_not_stored(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, "Felejtsd el az egészet!", "Jegyezd meg ezt!")
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        for _ in range(2):
            await turn(room, robot)
        assert prompts == []
        assert all(m.recent() == () for m in room.listener.shared.memories.values())


async def test_the_robot_names_the_way_out() -> None:
    assert "felnőtt" in FORGOTTEN[Forgotten.UNKNOWN]
