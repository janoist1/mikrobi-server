"""What a proposal of the model may do, on a real store and a fake Home Assistant over HTTP."""

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import ClientTimeout

from addon.v1.homes import load
from mikrobi.language import pack
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.storage import operations
from mikrobi.storage.store import FILE, Place, StorageError, Store, opened
from mikrobi.tools.home import client, control, speech
from mikrobi.tools.home.client import RestAssistant, open_pool
from mikrobi.tools.home.control import KEPT, NAME, Hand, Home
from mikrobi.tools.home.ports import Sent
from tests.sv_032.house import HEATING, LAMP, TOKEN, FakeHome, configure, fake_home

pytestmark = pytest.mark.asyncio
PLACE = Place("h1", "h1d1")


class Room:
    def __init__(self, fake: FakeHome, home: Home, store: Store, folder: Path) -> None:
        self.fake, self.home, self.store, self.folder = fake, home, store, folder
        self.live = True
        self.turns = count(1)
        self.lost: list[str] = []
        self.hand = self.connect("s1")

    def connect(self, sid: str) -> Hand:
        self.hand = Hand(self.home, self.store, PLACE, sid, self.lost.append)
        return self.hand

    async def ask(self, heard: str, *proposed: dict[str, Any], turn: int | None = None) -> str:
        """One turn as SV-017 makes it: "yes" and "no" to our question need no model."""
        calls = tuple(ToolCall(str(n), NAME, args, "") for n, args in enumerate(proposed))
        settled = self.hand.settles(heard)
        assert settled != bool(calls), "the model was asked, or it was not"
        number = next(self.turns) if turn is None else turn
        said = await self.hand.run(number, lambda: self.live, heard, calls)
        self.hand.asked()
        return said

    @property
    def lamp(self) -> str:
        return str(self.fake.states[LAMP]["state"])

    @property
    def target(self) -> float:
        return float(self.fake.states[HEATING]["attributes"]["temperature"])

    async def outcomes(self) -> list[str]:
        found = await self.store.run(
            PLACE, lambda rows: rows.select("operations", "outcome", tail="ORDER BY rowid")
        )
        return [str(outcome) for (outcome,) in found]


@asynccontextmanager
async def opened_room(folder: Path, words: list[str]) -> AsyncIterator[Room]:
    async with fake_home() as fake, open_pool() as pool:
        configure(folder, fake.url)
        (allowed,) = load(folder, frozenset({"h1"})).values()
        rest = RestAssistant(pool, allowed.url, allowed.token, words.append)
        home = Home(allowed.known, rest)
        async with opened(str(folder), words.append) as store:
            yield Room(fake, home, store, folder)


@pytest.fixture
def words() -> list[str]:
    return []


@pytest_asyncio.fixture
async def room(
    tmp_path: Path, words: list[str], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Room]:
    monkeypatch.setattr(client, "LIMITS", ClientTimeout(total=0.3))
    async with opened_room(tmp_path / "data", words) as made:
        yield made


def do(action: str, device: str = "lámpa", value: float | None = None) -> dict[str, Any]:
    return {"device": device, "action": action} | ({} if value is None else {"value": value})


async def test_the_three_requests_of_the_goal(room: Room) -> None:
    assert await room.ask("Kapcsold fel a lámpát!", do("turn_on")) == "A lámpa felkapcsolva."
    assert room.lamp == "on"
    said = await room.ask("Hány fok van a nappaliban?", do("status", "nappali hőmérséklet"))
    assert said == "A nappali hőmérséklet húsz és fél fok."
    said = await room.ask("Vedd le a fűtést fél fokkal!", do("lower", "fűtés", 0.5))
    assert said == "A fűtés húsz és fél fokra állítva."
    assert room.fake.calls == [
        ("light.turn_on", {"entity_id": LAMP}),
        ("climate.set_temperature", {"entity_id": HEATING, "temperature": 20.5}),
    ]
    assert await room.outcomes() == ["done", "done"]


@pytest.mark.parametrize(
    ("heard", "proposed", "service", "said"),
    [
        ("Kapcsold le a kislámpát", do("turn_off", "kislámpa"), "light.turn_off", "lekapcsolva"),
        ("Kapcsold ki a fűtést", do("turn_off", "fűtés"), "climate.turn_off", "kikapcsolva"),
        ("Legyen 40 százalék", do("set", "lámpa", 40), "light.turn_on", "negyven százalékra"),
        ("Vedd lejjebb", do("lower", "lámpa"), "light.turn_on", "harminc százalékra"),
        ("Állítsd 22 fokra", do("set", "fűtés", 21.9), "climate.set_temperature", "huszonkét fok"),
        ("Vedd feljebb egy fokkal", do("raise", "fűtés", 1), "climate.set_temperature", "huszon"),
    ],
)
async def test_the_service_matrix(
    room: Room, heard: str, proposed: dict[str, Any], service: str, said: str
) -> None:
    room.fake.states[LAMP] = {"state": "on", "attributes": {"brightness": 128}}
    assert said in await room.ask(heard, proposed)
    assert [name for name, _ in room.fake.calls] == [service]
    assert await room.outcomes() == ["done"]


@pytest.mark.parametrize(
    ("heard", "proposed", "question"),
    [
        ("Kapcsold le a lámpát!", do("turn_on"), "Felkapcsoljam a lámpát?"),
        ("Kapcsold a lámpát!", do("turn_on"), "Felkapcsoljam a lámpát?"),
        ("Kapcsold fel, vagyis le!", do("turn_on"), "Felkapcsoljam a lámpát?"),
        ("Ne kapcsold fel a lámpát!", do("turn_on"), "Felkapcsoljam a lámpát?"),
        ("Vedd fel fél fokkal!", do("lower", "fűtés", 0.5), "Húsz és fél fokra állítsam a fűtést?"),
        ("Fázom.", do("raise", "fűtés"), "Huszonegy és fél fokra állítsam a fűtést?"),
        ("Vedd le 22 fokra!", do("set", "fűtés", 22), "Huszonkét fokra állítsam a fűtést?"),
    ],
)
async def test_words_that_do_not_agree_are_asked_back(
    room: Room, heard: str, proposed: dict[str, Any], question: str
) -> None:
    before = room.lamp, room.target
    assert await room.ask(heard, proposed) == f"{pack.home.DOUBT} {question}"
    assert (room.lamp, room.target) == before and room.fake.calls == []
    said = await room.ask("Igen, légyszi.")
    assert len(room.fake.calls) == 1 and said.endswith(("felkapcsolva.", "állítva."))
    await room.ask("Még egyszer: igen.", do("status"))
    assert len(room.fake.calls) == 1, "one yes does one thing"


@pytest.mark.parametrize(
    "proposed",
    [do("turn_on"), do("raise", "fűtés"), do("lower", "fűtés", 1), do("set", "fűtés", 22)],
)
async def test_a_tale_or_a_note_changes_nothing(room: Room, proposed: dict[str, Any]) -> None:
    """The model read "kapcsold fel a lámpát" there, but the words that were heard have none."""
    for heard in ("Folytasd a mesét!", "Sapka!", "Mesélj még 3 percig!"):
        assert (await room.ask(heard, proposed)).startswith(pack.home.DOUBT)
        room.hand.forget()
    assert room.fake.calls == [] and await room.outcomes() == []


@pytest.mark.parametrize(
    ("heard", "proposed", "question"),
    [
        ("Kapcsold fel a lámpát!", do("turn_on", "fűtés"), "Bekapcsoljam a fűtést?"),
        ("Kapcsold le a kislámpát!", do("turn_off", "fűtés"), "Kikapcsoljam a fűtést?"),
        ("Legyen a fűtés 22 fok!", do("set", "lámpa", 22), "Huszonkét százalékra állítsam"),
        ("Oltsd le a futesemet!", do("turn_off"), "Lekapcsoljam a lámpát?"),
    ],
)
async def test_another_device_than_the_named_one_is_asked_back(
    room: Room, heard: str, proposed: dict[str, Any], question: str
) -> None:
    said = await room.ask(heard, proposed)
    assert said.startswith(f"{pack.home.DOUBT} {question}") and room.fake.calls == []
    await room.ask("Igen.")
    assert len(room.fake.calls) == 1


async def test_without_one_named_device_the_model_decides(room: Room) -> None:
    assert await room.ask("Kapcsold fel a villanyt!", do("turn_on")) == "A lámpa felkapcsolva."
    said = await room.ask("Vedd le a fűtést, ne a lámpát!", do("lower", "fűtés"))
    assert pack.home.DOUBT in said, "a ne"
    said = await room.ask("A lámpa jó, vedd le a fűtést!", do("lower", "fűtés"))
    assert said == "A fűtés húsz és fél fokra állítva."


async def test_a_light_that_is_on_already_was_probably_misheard(room: Room) -> None:
    room.fake.states[LAMP]["state"] = "on"
    question = "A lámpa már ég. Lekapcsoljam?"
    assert await room.ask("Kapcsold fel a lámpát!", do("turn_on")) == question
    assert room.fake.calls == []
    assert await room.ask("Nem.") == pack.home.LEFT and room.lamp == "on"
    assert await room.ask("Kapcsold fel a lámpát!", do("turn_on")) == question
    assert await room.ask("Igen") == "A lámpa lekapcsolva." and room.lamp == "off"


async def test_a_yes_belongs_only_to_the_question_just_heard(room: Room) -> None:
    async def pose() -> None:
        assert pack.home.DOUBT in await room.ask("Kapcsold a lámpát!", do("turn_on"))

    await pose()
    await room.ask("Hány fok van?", do("status", "fűtés"))
    assert not room.hand.settles("Igen."), "another question came between"
    await pose()
    room.hand.forget()
    assert not room.hand.settles("Igen."), "the conversation is over"
    calls = (ToolCall("1", NAME, do("turn_on"), ""),)
    await room.hand.run(90, lambda: True, "Kapcsold a lámpát!", calls)
    assert not room.hand.settles("Igen."), "the robot was stopped before its end"
    await pose()
    room.connect("s2")
    assert not room.hand.settles("Igen."), "another connection"
    assert pack.home.DOUBT in await room.ask("Igen.", do("turn_on")), (
        "the model may not agree for us"
    )
    assert room.fake.calls == []


@pytest.mark.parametrize(
    ("proposed", "said"),
    [
        (do("turn_on", "bejárati zár"), pack.home.UNKNOWN),
        (do("turn_on", "light.lamp_one"), pack.home.UNKNOWN),
        (do("turn_on", "nappali hőmérséklet"), "A nappali hőmérséklet ezt nem tudja."),
        (do("unlock"), pack.home.CONFUSED),
        (do("set"), pack.home.CONFUSED),
        (do("turn_on") | {"entity": "lock.door"}, pack.home.CONFUSED),
        (do("set") | {"value": True}, pack.home.CONFUSED),
        (do("set") | {"value": "20"}, pack.home.CONFUSED),
        (do("raise", "fűtés", -1), pack.home.CONFUSED),
        (do("set", "lámpa", 81), "A lámpa csak egy és nyolcvan százalék között állítható."),
        (do("set", "lámpa", 0), "A lámpa csak egy és nyolcvan százalék között állítható."),
        (do("set", "fűtés", 24.5), "A fűtés csak tizennyolc és huszonnégy fok között állítható."),
        (do("raise", "fűtés", 5), "A fűtés csak tizennyolc és huszonnégy fok között állítható."),
        (
            do("set", "fűtés", 10**400),
            "A fűtés csak tizennyolc és huszonnégy fok között állítható.",
        ),
        (do("raise"), "A lámpa nem ég."),
    ],
)
async def test_everything_else_is_refused(room: Room, proposed: dict[str, Any], said: str) -> None:
    assert await room.ask("Kapcsold fel, vedd feljebb!", proposed) == said
    assert room.fake.calls == [] and await room.outcomes() == []


async def test_one_change_at_a_time_but_several_readings(room: Room) -> None:
    both = do("status", "nappali hőmérséklet"), do("status")
    said = await room.ask("Hány fok van, és ég a lámpa?", *both)
    assert said == "A nappali hőmérséklet húsz és fél fok. A lámpa nem ég."
    said = await room.ask("Kapcsold fel, és mennyi?", do("turn_on"), do("status"))
    assert said == pack.home.ONE_AT_A_TIME and room.fake.calls == []


# What nobody knows for sure


@pytest.mark.parametrize("fault", ["lost", "late"])
async def test_an_uncertain_change_is_read_back(room: Room, fault: str) -> None:
    room.fake.fault = fault
    assert await room.ask("Kapcsold fel a lámpát!", do("turn_on")) == "A lámpa felkapcsolva."
    assert len(room.fake.calls) == 1 and room.fake.reads == 2
    assert await room.outcomes() == ["done"]


async def test_a_change_that_is_not_seen_stays_uncertain(room: Room, words: list[str]) -> None:
    room.fake.fault = "stuck"
    said = await room.ask("Kapcsold fel a lámpát!", do("turn_on"), turn=7)
    assert said == f"{pack.home.UNSURE} A lámpa nem ég."
    assert words == ["UNCERTAIN"]
    room.fake.fault = ""
    # The same operation again, as no caller should: it only reads.
    said = await room.ask("Kapcsold fel a lámpát!", do("turn_on"), turn=7)
    assert said == f"{pack.home.UNSURE} A lámpa nem ég."
    assert len(room.fake.calls) == 1 and await room.outcomes() == ["uncertain"]
    room.fake.unreadable = True
    call = room.hand._act(7, lambda: True, speech.Step(room.home.known[0]))
    assert await call == pack.home.UNSURE
    assert len(room.fake.calls) == 1


async def test_a_cancelled_turn_repeats_nothing_after_the_reconnect(room: Room) -> None:
    room.fake.fault = "lost"
    task = asyncio.create_task(room.ask("Kapcsold fel a lámpát!", do("turn_on")))
    await room.fake.called.wait()
    task.cancel()
    await asyncio.wait({task})
    assert task.cancelled()
    room.connect("s2")
    room.fake.fault = ""
    said = await room.ask("Kapcsold fel a lámpát!", do("turn_on"))
    assert said == "A lámpa már ég. Lekapcsoljam?"
    assert len(room.fake.calls) == 1 and await room.outcomes() == ["uncertain"]


@pytest.mark.parametrize("fault", [400, 401, 404])
async def test_a_refused_change_is_told(room: Room, fault: int) -> None:
    room.fake.fault = fault
    said = await room.ask("Kapcsold fel a lámpát!", do("turn_on"))
    assert said == "Nem sikerült, a lámpa nem fogadta el a kérést."
    assert await room.outcomes() == ["not_done"] and room.fake.reads == 1


async def test_a_turn_that_is_over_changes_nothing(room: Room) -> None:
    room.live = False
    await room.ask("Kapcsold fel a lámpát!", do("turn_on"))
    assert room.fake.calls == [] and await room.outcomes() == ["not_done"]


async def test_no_change_without_its_record(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: object) -> Any:
        raise StorageError("SQLITE_FULL")

    with monkeypatch.context() as patch:
        patch.setattr(control, "begin", broken)
        said = await room.ask("Kapcsold fel a lámpát!", do("turn_on"))
        assert said == pack.home.UNRECORDED and room.fake.calls == []
        assert "okosotthon" not in said, "the home is well, so nobody has to look there"
    assert room.lost == ["SQLITE_FULL"]
    monkeypatch.setattr(control, "settle", broken)
    assert await room.ask("Kapcsold fel a lámpát!", do("turn_on")) == "A lámpa felkapcsolva."
    assert await room.outcomes() == ["uncertain"]


async def test_no_change_without_a_state(room: Room) -> None:
    room.fake.states[LAMP]["state"] = "unavailable"
    said = await room.ask("Kapcsold fel a lámpát!", do("turn_on"))
    assert said == "A lámpa most nem elérhető."
    room.fake.unreadable = True
    assert await room.ask("Kapcsold fel a lámpát!", do("turn_on")) == pack.home.UNAVAILABLE
    assert await room.ask("Ég a lámpa?", do("status")) == pack.home.UNAVAILABLE
    assert room.fake.calls == []


async def test_old_operations_go(room: Room) -> None:
    def fill(rows: Any) -> None:
        for number in range(KEPT + 5):
            rows.insert("operations", id=f"old:{number}", request="", outcome="done", result="")

    await room.store.run(PLACE, fill)
    await room.store.run(Place("h2", "h2d1"), fill)
    room.connect("s2")
    left = await room.store.run(PLACE, lambda rows: rows.select("operations", "id"))
    assert len(left) == KEPT
    assert ("old:0",) not in left and (f"old:{KEPT + 4}",) in left
    other = await room.store.run(Place("h2", "h2d1"), lambda rows: rows.select("operations", "id"))
    assert len(other) == KEPT + 5


async def test_the_record_comes_before_the_request(
    room: Room, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[Any]] = []
    call = room.home.assistant.call

    async def looked(*args: Any) -> Any:
        with sqlite3.connect(room.folder / FILE) as file:
            seen.append(file.execute("SELECT id, outcome FROM operations").fetchall())
        file.close()
        return await call(*args)

    monkeypatch.setattr(room.home.assistant, "call", looked)
    await room.ask("Kapcsold fel a lámpát!", do("turn_on"), turn=3)
    assert seen == [[("s1:3", operations.Outcome.UNCERTAIN)]]


async def test_the_token_is_nowhere(
    room: Room, words: list[str], monkeypatch: pytest.MonkeyPatch, capfd: Any, caplog: Any
) -> None:
    rest = room.home.assistant
    assert isinstance(rest, RestAssistant)
    rest._headers = {"Authorization": "Bearer another-secret"}
    assert await room.ask("Ég a lámpa?", do("status")) == pack.home.UNAVAILABLE
    rest._url = "http://127.0.0.1:1"
    assert await rest.read(LAMP) is None
    assert await rest.call("turn_on", LAMP, {}) is Sent.REFUSED
    assert words == ["TOKEN", "CONNECTION", "CONNECTION"]
    shown = f"{rest!r}{room.hand!r}{room.home!r}{capfd.readouterr()}{caplog.text}"
    assert "secret" not in shown and TOKEN not in shown and "127.0.0.1" not in shown
