"""The whole server: spoken orders without a model, and notes made while nobody talks."""

import asyncio
import sqlite3
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from addon.speech.doubles import ScriptedGateway, Step
from addon.v1 import families
from addon.v1.errand import ErrandError, errands
from addon.v1.house import ZONE
from addon.v1.providers import ANSWER, QUESTION, Chosen, Open
from mikrobi.dialogue.prompt import Prompt, json_bytes
from mikrobi.dialogue.turn.history import History
from mikrobi.dialogue.turn.ports import ToolCall
from mikrobi.language.hu.memory import FACTS, NOTES
from mikrobi.language.hu.prompt import EARLIER
from mikrobi.memory.context.commands import FORGOTTEN
from mikrobi.memory.context.digest import SYSTEM, Ask, Refused
from mikrobi.memory.context.family import Context, Forgotten
from mikrobi.memory.history.memory import remembered
from mikrobi.sessions.core.ports import Clock
from mikrobi.storage.store import FILE, Place, opened
from tests.harness.clock import Clock as VirtualClock
from tests.integration.v1.rig import SECOND, Lab, Tls, lab
from tests.integration.v1.test_talk import BYE, again, scripted, turn

pytestmark = pytest.mark.asyncio
PLACE = Place("h1", "h1d1")
KEEP, DROP = "Jegyezd meg, hogy Zoé szereti a dínókat.", "Felejtsd el, hogy Zoé szereti a dínókat!"
FACT = f"{FACTS}\n- ma: Zoé szereti a dínókat"
TOLD = f"Kérdés: {QUESTION}\nVálasz: {ANSWER}"
DAY_MS = 86_400_000


def table(data: Path, query: str) -> list[Any]:
    with sqlite3.connect(data / FILE) as file:
        found = file.execute(query).fetchall()
    file.close()
    return found


def captions(robot: Any) -> list[str]:
    return [m["caption"] for m in robot.log if m["type"] == "cue"]


async def test_the_robot_remembers_and_forgets_when_it_is_told(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, KEEP, QUESTION, "Zoé a dínókat szereti?", DROP, BYE, "Miért?")
    data = tmp_path / "data"
    async with lab(loopback_tls, monkeypatch, providers=said, data=data) as room:
        robot = room.robot()
        await room.connect(robot)
        assert await turn(room, robot) == "idle"
        assert prompts == [], "no model decides about it"
        assert [text for (text,) in table(data, "SELECT text FROM facts")] == [
            "Zoé szereti a dínókat"
        ]
        await turn(room, robot)
        assert prompts[0].context == FACT, "on the very next turn, and only as a fact"
        assert await again(room, robot) == "context"
        await turn(room, robot)
        assert prompts[1].context == f"{FACT}\n{TOLD}"
        await turn(room, robot)
        assert len(prompts) == 2
        assert await again(room, robot) == "context"
        assert await turn(room, robot) == "sleep", "it was no first word"
        await turn(room, robot)
        assert prompts[2].context.startswith(f"{EARLIER}\n{TOLD}\nKérdés: {BYE}\n")
        assert "dínó" not in prompts[2].context, "nothing of it is left"
    assert table(data, "SELECT text FROM facts") == []
    assert [q for (q,) in table(data, "SELECT question FROM turns ORDER BY n")] == [
        QUESTION,
        BYE,
        "Miért?",
    ]


async def test_the_other_household_hears_nothing_of_it(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    data = tmp_path / "data"
    first = scripted(prompts, KEEP, DROP)
    async with lab(loopback_tls, monkeypatch, providers=first, data=data) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.connect(other)
        await turn(room, robot)
        await turn(room, other)
        assert FORGOTTEN[Forgotten.UNKNOWN] in " ".join(captions(other))
        await turn(room, other)
        assert prompts[0].context == ""
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts), data=data) as room:
        robot = room.robot(0)
        await room.connect(robot)
        await turn(room, robot)
        assert prompts[1].context == FACT, "also after a restart"


async def test_without_a_folder_an_order_is_a_question(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts, KEEP)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        assert [prompt.text for prompt in prompts] == [KEEP]


async def test_the_block_stands_first_and_gets_the_room_first() -> None:
    history = History(lambda: (("Egy?", "Egy."),))
    rooms: list[int] = []

    def about(room: int) -> str:
        rooms.append(room)
        return "- tény" if room >= json_bytes("- tény") else ""

    history.about = about
    said = f"{EARLIER}\nKérdés: Egy?\nVálasz: Egy."
    assert history.context(1_000) == f"- tény\n{said}"
    assert history.context(json_bytes("- tény")) == "- tény"
    assert history.context(json_bytes("- tény") - 1) == "" and rooms[0] == 1_000


# Digests


def writing(
    asked: list[Prompt],
    prompts: list[Prompt],
    reply: Iterable[Step],
    said: tuple[str, ...] = (),
    told: tuple[Step, ...] = (ANSWER,),
) -> Open:
    """The scripted set with a model for the notes."""

    @asynccontextmanager
    async def opening(clock: Clock) -> AsyncIterator[Chosen]:
        def answer(prompt: Prompt) -> Iterable[Step]:
            asked.append(prompt)
            return reply

        async with scripted(prompts, *said, reply=told)(clock) as chosen:
            gateway = ScriptedGateway(clock, answer)
            yield Chosen(chosen.providers, None, errands(gateway, clock))

    return opening


async def passes(room: Lab, seconds: int, done: Callable[[], bool] = lambda: False) -> bool:
    """Let time pass in steps."""
    for _ in range(seconds // 5):
        await room.run(5 * SECOND)
        if done():
            return True
    return False


async def yesterday(data: Path) -> None:
    data.mkdir(mode=0o700)

    def then() -> int:
        return time.time_ns() // 1_000_000 - DAY_MS

    async with opened(str(data), lambda _: None) as store:
        for place in (PLACE, Place("h2", "h2d1")):
            memory = await remembered(store, place, ZoneInfo(ZONE), then)
            memory.begin("a", f"Holnap {place.household} állatkertbe megy.")
            memory.heard("a", "De jó!")


async def test_notes_are_made_while_nobody_talks(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    monkeypatch.setattr(families, "report", lambda event, **_: events.append(event))
    asked: list[Prompt] = []
    prompts: list[Prompt] = []
    data = tmp_path / "data"
    await yesterday(data)
    providers = writing(asked, prompts, ["- Állatkertbe ", "mennek.\n"])
    async with lab(loopback_tls, monkeypatch, providers=providers, data=data) as room:
        robot = room.robot()
        await room.connect(robot)
        await passes(room, 50)
        await turn(room, robot)
        await passes(room, 50)
        assert asked == [], "somebody has just talked"
        assert await passes(room, 60, lambda: len(events) == 2)
        assert [prompt.messages()[0] for prompt in asked] == [
            {"role": "system", "content": SYSTEM}
        ] * 2
        assert [prompt.text for prompt in asked] == [
            f"Család: Holnap {home} állatkertbe megy.\nRobot: De jó!" for home in ("h1", "h2")
        ]
        await turn(room, robot)
        assert f"{NOTES}\n- tegnap: Állatkertbe mennek.\n{EARLIER}" in prompts[-1].context
        with room.silence():
            await passes(room, 1_500)
    async with lab(loopback_tls, monkeypatch, providers=providers, data=data) as room:
        await passes(room, 1_500)
    assert len(asked) == 2 and events == ["digest_made"] * 2
    assert table(data, "SELECT count(*) FROM facts") == [(0,)]


async def test_doubles_never_make_a_memory(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    await yesterday(data)
    async with lab(loopback_tls, monkeypatch, data=data) as room:
        await passes(room, 1_500)
    assert table(data, "SELECT count(*) FROM notes") == [(0,)]
    assert table(data, "SELECT count(*) FROM digests") == [(0,)]


async def test_a_failing_model_is_tried_again_later_and_an_end_cuts_it_off(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    monkeypatch.setattr(families, "report", lambda event, **_: events.append(event))
    asked: list[Prompt] = []
    data = tmp_path / "data"
    await yesterday(data)
    bad = writing(asked, [], ["Nem."])
    async with lab(loopback_tls, monkeypatch, providers=bad, data=data) as room:
        assert await passes(room, 100, lambda: len(events) == 2)
        await passes(room, 500)
        assert len(asked) == 2
        assert await passes(room, 200, lambda: len(events) == 4)
    stalled = writing(asked, [], ["- Egy", None])
    async with lab(loopback_tls, monkeypatch, providers=stalled, data=data) as room:
        assert await passes(room, 100, lambda: len(asked) == 5)
    assert table(data, "SELECT attempts, done FROM digests ORDER BY household") == [(3, 0), (2, 0)]


async def test_an_errand_tells_what_was_sent() -> None:
    clock = VirtualClock()

    def failing(prompt: Prompt) -> Iterable[Step]:
        yield "- Egy"
        raise ValueError

    broken = errands(ScriptedGateway(clock, failing), clock)
    with pytest.raises(ErrandError):
        await broken(PLACE, "rules", "text")

    class Closed:
        async def stream(self, *_: object) -> tuple[ToolCall, ...]:
            raise ValueError

    with pytest.raises(Refused):
        await errands(Closed(), clock)(PLACE, "rules", "text")


async def test_a_turn_that_says_nothing_for_long_is_no_silence() -> None:
    clock = VirtualClock()
    asked: list[int] = []
    turn_runs = True

    class One:
        async def digest(self, ask: object) -> bool:
            asked.append(clock.now)
            return False

    homes = families.Families(clock, {"h1": cast(Context, One())})
    task = asyncio.create_task(homes.digest(cast(Ask, object()), lambda: turn_runs))
    await clock.advance(400 * SECOND)
    assert asked == []
    turn_runs = False
    await clock.advance(120 * SECOND)
    assert len(asked) == 1
    task.cancel()
    await asyncio.wait({task})
