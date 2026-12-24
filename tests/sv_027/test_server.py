"""The robot remembers: the whole server, a data folder and a restart."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from addon.v1 import memory
from addon.v1.__main__ import options
from addon.v1.providers import ANSWER, QUESTION
from addon.v1.talk import _before
from mikrobi.dialogue.prompt import Prompt, json_bytes
from mikrobi.dialogue.turn.history import MAX_EXCHANGES, History
from mikrobi.language.hu.prompt import EARLIER, PRESENT
from mikrobi.storage.store import FILE, StorageError
from tests.integration.v1.rig import SECOND, Tls, lab
from tests.integration.v1.test_talk import BYE, again, scripted, turn

TOLD = f"Kérdés: {QUESTION}\nVálasz: {ANSWER}"


def rows(data: Path) -> list[tuple[str, str, str]]:
    with sqlite3.connect(data / FILE) as file:
        found = file.execute("SELECT household, question, answer FROM turns ORDER BY n").fetchall()
    file.close()
    return found


@pytest.mark.asyncio
async def test_a_new_conversation_starts_with_the_last_one(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    said: list[Any] = []
    monkeypatch.setattr(memory, "report", lambda *line, **fields: said.append((line, fields)))
    prompts: list[Prompt] = []
    data = tmp_path / "data"
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts), data=data) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.connect(other)
        await turn(room, robot)
        await turn(room, robot)
        assert [prompt.context for prompt in prompts] == ["", TOLD]
        await room.run(600 * SECOND)
        await turn(room, robot)
        assert prompts[2].context == f"{EARLIER}\n{TOLD}\n{TOLD}"
        await turn(room, robot)
        assert prompts[3].context == f"{EARLIER}\n{TOLD}\n{TOLD}\n{PRESENT}\n{TOLD}"
        await turn(room, other)
        assert prompts[4].context == "", "the other household"
        assert data.stat().st_mode & 0o777 == 0o700
    prompts.clear()
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts), data=data) as room:
        for index in (0, 1):
            robot = room.robot(index)
            assert await room.connect(robot) == "fresh"
            await turn(room, robot)
    assert prompts[0].context == "\n".join([EARLIER, *[TOLD] * 4])
    assert prompts[1].context == f"{EARLIER}\n{TOLD}"
    assert [household for household, _, _ in rows(data)] == ["h1"] * 4 + ["h2", "h1", "h2"]
    assert said == []


@pytest.mark.asyncio
async def test_only_what_was_played_is_kept_and_a_hello_stays_a_hello(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    long = [(ANSWER + " ") * 3]
    first = scripted(prompts, reply=long)
    async with lab(loopback_tls, monkeypatch, providers=first, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        await room.ask(robot, "manual")
        mine = next(iter(room.listener.shared.memories.values()))
        await room.until(lambda: mine.recent() != ())
        robot.act("cancel", reason="button")
        await room.rest()
    ((_, _, kept),) = rows(tmp_path / "data")
    assert kept and long[0].startswith(kept) and len(kept) < len(long[0].strip())
    prompts.clear()
    second = scripted(prompts, BYE, "Miért?")
    async with lab(loopback_tls, monkeypatch, providers=second, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        assert await turn(room, robot) != "sleep", "the first word of a conversation is a hello"
        await turn(room, robot)
        assert f"Válasz: {kept}\n" in prompts[-1].context + "\n"


@pytest.mark.asyncio
async def test_a_resumed_conversation_is_not_told_twice(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    providers = scripted(prompts, "Egy?", "Kettő?", "Három?")
    data = tmp_path / "data"
    async with lab(loopback_tls, monkeypatch, providers=providers, data=data) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        await room.run(200 * SECOND)
        await turn(room, robot)
        assert await again(room, robot) == "context"
        await turn(room, robot)
    first, second = (f"Kérdés: {q}\nVálasz: {ANSWER}" for q in ("Egy?", "Kettő?"))
    assert prompts[2].context == f"{EARLIER}\n{first}\n{PRESENT}\n{second}"


def test_a_repeated_exchange_hides_no_earlier_ones() -> None:
    hello, old, new = ("Mikrobi!", "Igen?"), ("Egy?", "Egy."), ("Kettő?", "Kettő.")
    assert _before((hello, old, hello, new), (hello, new)) == (hello, old)
    assert _before((hello, old, hello, hello), (hello, hello)) == (hello, old)
    assert _before((old, new), (hello, new)) == (old,), "more was resumed than is stored"


@pytest.mark.asyncio
async def test_a_full_disk_stops_no_conversation(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    said: list[Any] = []
    monkeypatch.setattr(memory, "report", lambda event, **fields: said.append((event, fields)))
    prompts: list[Prompt] = []
    data = tmp_path / "data"
    async with lab(loopback_tls, monkeypatch, providers=scripted(prompts), data=data) as room:
        robot = room.robot()
        await room.connect(robot)
        (store,) = {remembered._store for remembered in room.listener.shared.memories.values()}
        monkeypatch.setattr(store, "_transact", _full)
        await turn(room, robot)
        await turn(room, robot)
        assert prompts[1].context == TOLD
    assert said and set(map(str, said)) == {str(("storage_failed", {"error": "SQLITE_FULL"}))}


def _full(*_: object) -> None:
    raise StorageError("SQLITE_FULL")


@pytest.mark.asyncio
async def test_a_folder_of_somebody_else_stops_the_start(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    said: list[Any] = []
    monkeypatch.setattr(memory, "report", lambda event, **fields: said.append((event, fields)))
    (tmp_path / "data").mkdir()
    (tmp_path / "data").chmod(0o755)
    with pytest.raises(StorageError):
        async with lab(loopback_tls, monkeypatch, data=tmp_path / "data"):
            raise AssertionError
    assert said == [("storage_failed", {"error": "FOLDER"})]


def test_the_option() -> None:
    assert options([]).data is None
    assert options(["--data", "somewhere"]).data == Path("somewhere")


def test_what_was_said_before_gets_only_the_rest_of_the_room() -> None:
    earlier = tuple((f"R{n}", "Rég.") for n in range(MAX_EXCHANGES + 1))
    history = History(lambda: earlier)
    assert history.context(10_000).split("\n")[:2] == [EARLIER, "Kérdés: R1"]
    one = json_bytes(EARLIER) + json_bytes("Kérdés: R12\nVálasz: Rég.")
    assert history.context(one) == f"{EARLIER}\nKérdés: R12\nVálasz: Rég."
    assert history.context(one - 1) == ""
    for number in range(MAX_EXCHANGES):
        spoken = history.open(f"Q{number}")
        spoken.say(1, "Jó.", True)
        spoken.progress(1)
        spoken.close()
        text = history.context(10_000)
        assert text.count("Kérdés: ") == MAX_EXCHANGES
        assert (EARLIER in text) == (PRESENT in text) == (number < MAX_EXCHANGES - 1)
        assert json_bytes(text) <= 10_000
    # A present exchange that does not fit leaves no hole behind which older ones appear.
    assert history.context(json_bytes("Kérdés: Q11\nVálasz: Jó.") + 5) == "Kérdés: Q11\nVálasz: Jó."
