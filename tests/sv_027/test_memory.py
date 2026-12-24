"""The spoken turns of one place on a simulated calendar."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from mikrobi.dialogue.story.tale import told
from mikrobi.dialogue.turn.plan import Modes, last_tale
from mikrobi.memory.history import memory as module
from mikrobi.memory.history.memory import RECENT, Memory, remembered
from mikrobi.storage.store import FILE, Place, StorageError, Store, opened

pytestmark = pytest.mark.asyncio
HOME, OTHER = Place("h1", "d1"), Place("h2", "d1")
ZONE = ZoneInfo("Europe/Budapest")


class Calendar:
    def __init__(self) -> None:
        self.now = datetime(2030, 3, 1, 12, tzinfo=UTC)

    def __call__(self) -> int:
        return int(self.now.timestamp() * 1_000)


class Home:
    """One folder over several starts of the server."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.calendar = Calendar()
        self.lost: list[str] = []
        folder.mkdir(mode=0o700)

    @asynccontextmanager
    async def start(self) -> AsyncIterator[tuple[Store, Memory, Memory]]:
        async with opened(str(self.folder), self.lost.append) as store:
            both = [
                await remembered(store, p, ZONE, self.calendar, last_tale) for p in (HOME, OTHER)
            ]
            yield store, both[0], both[1]


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path / "data")


def say(memory: Memory, id: str) -> None:
    memory.begin(id, f"question {id}")
    memory.heard(id, f"answer {id}")


async def answers(memory: Memory, day: str) -> list[tuple[str, str]]:
    return [(turn.id, turn.answer) for turn in await memory.read(day)]


async def stored(store: Store, table: str) -> list[str]:
    work = await store.run(HOME, lambda rows: rows.select(table, "day", tail="ORDER BY day"))
    return [str(day) for (day,) in work]


async def test_what_was_played_is_there_after_a_restart(home: Home) -> None:
    async with home.start() as (_, memory, other):
        say(memory, "a")
        memory.begin("b", "question b")
        memory.heard("b", "One.")
        memory.heard("b", "One. Two.")
        memory.begin("c", "never answered")
        say(other, "a")
        assert memory.recent() == (("question a", "answer a"), ("question b", "One. Two."))
    async with home.start() as (_, memory, other):
        assert memory.recent() == (("question a", "answer a"), ("question b", "One. Two."))
        (a, b, c) = await memory.read("2030-03-01")
        assert (c.question, c.answer) == ("never answered", "") and a.at_ms == home.calendar()
        assert repr(b) == "SpokenTurn(redacted)"
        assert await answers(other, "2030-03-01") == [("a", "answer a")]
    assert home.lost == []


async def test_recent_is_bounded_and_the_same_after_a_restart(home: Home) -> None:
    async with home.start() as (_, memory, _other):
        for number in range(RECENT + 3):
            say(memory, str(number))
            memory.begin(f"{number} silent", "nothing was played")
        before = memory.recent()
        assert [q for q, _ in before] == [f"question {n}" for n in range(3, RECENT + 3)]
        memory.begin("last", "question last")
        assert memory.recent() == before, "a question alone pushes nothing out"
        memory.heard("last", "answer last")
        assert memory.recent() == (*before[1:], ("question last", "answer last"))
        before = memory.recent()
    async with home.start() as (_, memory, _other):
        assert memory.recent() == before


TALE = [("Mesélj egy mesét!", "Volt egy róka."), ("Folytasd!", "Elindult.")]


async def talk(memory: Memory, *exchanges: tuple[str, str], tag: str) -> None:
    for number, (question, answer) in enumerate(exchanges):
        memory.begin(f"{tag}{number}", question)
        memory.heard(f"{tag}{number}", answer)


async def test_the_last_tale_stays_in_reach(home: Home) -> None:
    fact = ("Hány lába van a póknak?", "Nyolc.")
    go_on = ("Folytasd!", "A pók sző is.")
    async with home.start() as (_, memory, other):
        await talk(memory, *TALE, fact, go_on, *[fact] * 30, tag="a")
        assert told("Folytasd a tegnapi mesét!", memory.recent()) == "Volt egy róka. Elindult."
        assert told("Folytasd!", memory.recent()) == ""
        assert len(memory.recent()) == RECENT + 3 and other.recent() == ()
    async with home.start() as (_, memory, _other):
        assert told("Folytasd a mesét!", memory.recent()) == "Volt egy róka. Elindult."
        await talk(memory, ("Mesélj még egyet!", "Volt egy medve."), *[fact] * 30, tag="b")
        assert told("Folytasd a mesét!", memory.recent()) == "Volt egy medve."
        await talk(memory, *[("Folytasd a mesét!", "Ment.")] * 40, *[fact] * 30, tag="c")
        assert told("Folytasd a mesét!", memory.recent()).startswith("Volt egy medve. Ment.")
        assert len(memory.recent()) <= 2 * RECENT + 1, "bounded"


async def test_a_device_between_and_after_the_parts_of_a_tale(home: Home) -> None:
    both, lamp = "Volt egy róka. A lámpa lekapcsolva.", "A lámpa lekapcsolva."
    async with home.start() as (_, memory, _other):
        memory.begin("a", "Mesélj egy mesét és kapcsold le a lámpát!")
        memory.heard("a", "Volt egy róka.")
        memory.heard("a", both, len(lamp) + 1)
        memory.begin("b", "Kapcsold le a lámpát!")
        memory.heard("b", lamp)
        memory.heard("b", lamp, len(lamp))  # It is known a moment later what it is about.
        await talk(memory, ("Folytasd!", "Elindult."), tag="c")
        assert [answer for _, answer in memory.recent()] == [both, lamp, "Elindult."]
        assert [answer for _, answer in memory.own()] == ["Volt egy róka.", "", "Elindult."]
        await talk(memory, *[("Hány óra van?", "Három.")] * 30, tag="d")
    for days in (0, 4):
        home.calendar.now += timedelta(days=days)
        async with home.start() as (store, memory, _other):
            if not days:
                plan = Modes().plan("Folytasd a mesét!", memory.own())
                assert "«Volt egy róka. Elindult.»" in plan.note, "nothing seems to be missing"
            assert (await stored(store, "days") == ["2030-03-01"]) == bool(days)
            turns = await memory.read("2030-03-01")
            assert [turn.own for turn in turns[:3]] == ["Volt egy róka.", "", "Elindult."]
            assert turns[0].answer == both


@pytest.mark.parametrize("what", ["turn", "day", "all"])
async def test_a_deleted_tale_is_out_of_reach(home: Home, what: str) -> None:
    async with home.start() as (_, memory, _other):
        await talk(memory, TALE[0], *[("Hány óra van?", "Három.")] * 20, tag="a")
        assert told("Folytasd a mesét!", memory.recent())
        if what == "turn":
            await memory.delete_turn("2030-03-01", "a0")
        elif what == "day":
            await memory.delete_day("2030-03-01")
        else:
            await memory.delete_all()
        assert "róka" not in str(memory.recent())
    async with home.start() as (_, memory, _other):
        assert "róka" not in str(memory.recent())


async def test_a_day_is_the_one_of_the_household(home: Home) -> None:
    """Midnight in Budapest is 23:00 UTC in winter and 22:00 in summer."""
    days = []
    async with home.start() as (_, memory, _other):
        for month, hour in ((1, 22), (1, 23), (7, 21), (7, 22)):
            home.calendar.now = datetime(2030, month, 10, hour, 59, tzinfo=UTC)
            say(memory, f"{month}-{hour}")
            days.append((await memory.days())[-1])
        # The answer goes on after midnight.
        home.calendar.now = datetime(2030, 7, 11, 21, 59, 59, tzinfo=UTC)
        memory.begin("late", "question")
        home.calendar.now += timedelta(seconds=5)
        memory.heard("late", "answer")
        assert ("late", "answer") in await answers(memory, "2030-07-11")
    assert days == ["2030-01-10", "2030-01-11", "2030-07-10", "2030-07-11"]


@pytest.mark.parametrize("restart", [True, False])
async def test_a_day_is_compressed_after_three_days(home: Home, restart: bool) -> None:
    async with home.start() as (store, memory, other):
        for id in ("b", "a"):
            say(memory, id)
        say(other, "o")
        home.calendar.now += timedelta(days=3)
        say(memory, "c")
        assert await stored(store, "days") == []
        home.calendar.now += timedelta(days=1)
        if not restart:
            say(memory, "d")
            assert await stored(store, "days") == ["2030-03-01"]
    async with home.start() as (store, memory, other):
        assert await stored(store, "days") == ["2030-03-01"]
        assert "2030-03-01" not in await stored(store, "turns")
        assert await answers(memory, "2030-03-01") == [("b", "answer b"), ("a", "answer a")]
        assert (await memory.days())[:2] == ["2030-03-01", "2030-03-04"]
        assert await answers(other, "2030-03-01") == [("o", "answer o")]
        assert [q for q, _ in memory.recent()] == ["question c", "question d"][: 2 - restart]
        # A clock that was set back adds to a day that is already compressed.
        home.calendar.now = datetime(2030, 3, 1, 13, tzinfo=UTC)
        say(memory, "e")
        assert [id for id, _ in await answers(memory, "2030-03-01")] == ["b", "a", "e"]
        home.calendar.now += timedelta(days=4)
    async with home.start() as (store, memory, _other):
        assert "2030-03-01" not in await stored(store, "turns")
        assert [id for id, _ in await answers(memory, "2030-03-01")] == ["b", "a", "e"]


async def test_a_broken_compression_changes_nothing(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with home.start() as (_, memory, _other):
        say(memory, "a")
    home.calendar.now += timedelta(days=4)
    with monkeypatch.context() as patch:

        def broken(data: bytes) -> bytes:
            raise MemoryError

        patch.setattr(module, "compress", broken)
        async with home.start() as (_, memory, _other):  # Nor does it stop the start.
            assert await answers(memory, "2030-03-01") == [("a", "answer a")]
    async with home.start() as (_, memory, _other):
        assert await answers(memory, "2030-03-01") == [("a", "answer a")]


@pytest.mark.parametrize("age", [0, 4])
@pytest.mark.parametrize("what", ["turn", "day", "all"])
async def test_nothing_deleted_comes_back(home: Home, what: str, age: int) -> None:
    async with home.start() as (_, memory, other):
        for id in ("a", "b"):
            say(memory, id)
            say(other, id)
        home.calendar.now += timedelta(days=1)
        say(memory, "c")
        home.calendar.now += timedelta(days=age)
    kept = {"turn": ["b", "c"], "day": ["c"], "all": []}[what]
    async with home.start() as (_, memory, _other):
        assert not await memory.delete_turn("2030-03-01", "c")
        assert not await memory.delete_turn("2030-03-02", "a")
        if what == "turn":
            assert await memory.delete_turn("2030-03-01", "a")
            assert not await memory.delete_turn("2030-03-01", "a")
        elif what == "day":
            await memory.delete_day("2030-03-01")
        else:
            await memory.delete_all()
    for _ in range(2):
        async with home.start() as (_, memory, other):
            left = [id for day in await memory.days() for id, _ in await answers(memory, day)]
            assert left == kept
            assert [q for q, _ in memory.recent()] == [f"question {i}" for i in kept if not age]
            assert len(await other.read("2030-03-01")) == 2, "another household is untouched"
        home.calendar.now += timedelta(days=4)
        age = age or 4
    if what == "turn" or age:
        assert b"question a" not in (home.folder / FILE).read_bytes()


async def test_a_turn_deleted_while_it_plays_stays_deleted(home: Home) -> None:
    async with home.start() as (_, memory, _other):
        for number, delete in enumerate(
            (
                lambda: memory.delete_turn("2030-03-01", "0"),
                lambda: memory.delete_day("2030-03-01"),
                memory.delete_all,
            )
        ):
            memory.begin(str(number), "question")
            memory.heard(str(number), "One.")
            await delete()
            memory.heard(str(number), "One. Two.")
            assert memory.recent() == () and await memory.days() == []
        say(memory, "next")
    async with home.start() as (_, memory, _other):
        assert memory.recent() == (("question next", "answer next"),)


async def test_a_lost_write_costs_no_conversation(home: Home) -> None:
    async with home.start() as (_, memory, _other):
        say(memory, "a")
        say(memory, "a")  # Never happens. It stands for any write that fails.
        assert memory.recent() == (("question a", "answer a"),)
        await memory.days()
    assert home.lost == ["SQLITE_CONSTRAINT_UNIQUE"]


async def test_a_delete_that_fails_says_so(home: Home) -> None:
    async with home.start() as (store, memory, _other):
        say(memory, "a")
        await store.run(HOME, lambda rows: rows._connection.execute("PRAGMA query_only = ON"))
        with pytest.raises(StorageError, match="^SQLITE_READONLY$"):
            await memory.delete_all()
