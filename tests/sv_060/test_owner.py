"""The owner's command, on a synthetic family."""

import asyncio
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from addon.v1.house import ZONE
from addon.v1.listener import utc_ms
from mikrobi.memory.asked.asked import Asked
from mikrobi.memory.context.family import known
from mikrobi.memory.history.memory import remembered
from mikrobi.storage.store import Place, opened
from tests.sv_060.home import Model
from tools.talk import folder, memory

DAY_MS = 86_400_000
PLACE = Place("h1", "h1d1")


def aside[T](work: Callable[[], T]) -> T:
    """asyncio.run() would take the loop of the other tests away from this thread."""
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(work).result()


class Owner:
    def __init__(self, private: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.private, self._capsys = private, capsys

    def does(self, *words: str, fails: bool = False) -> str:
        assert aside(lambda: memory.main([str(self.private), *words])) == int(fails)
        said = self._capsys.readouterr()
        assert said.err == ""
        return said.out


@pytest.fixture
def owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Owner:
    monkeypatch.setattr(folder, "require_unpublished", lambda _: None)  # Starts git. See PR-030.
    monkeypatch.setattr(memory, "on_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "igen")
    return Owner(tmp_path, capsys)


def talked(private: Path, *questions: str) -> str:
    """Yesterday. Returns that day."""

    async def work() -> str:
        data = private / folder.MEMORY
        data.mkdir(mode=0o700, exist_ok=True)

        def then() -> int:
            return time.time_ns() // 1_000_000 - DAY_MS

        async with opened(str(data), lambda _: None) as store:
            kept = await remembered(store, PLACE, ZoneInfo(ZONE), then)
            for number, question in enumerate(questions):
                kept.begin(str(number), question)
                kept.heard(str(number), "Értem.")
            return kept.today()

    return aside(lambda: asyncio.run(work()))


def noted(private: Path) -> None:
    async def work() -> None:
        async with opened(str(private / folder.MEMORY), lambda _: None) as store:
            kept = await remembered(store, PLACE, ZoneInfo(ZONE), utc_ms)
            context = await known(store, "h1", {PLACE: kept}, Asked())
            assert await context.digest(Model())

    aside(lambda: asyncio.run(work()))


def test_the_owner_keeps_the_facts(owner: Owner) -> None:
    today = datetime.now(ZoneInfo(ZONE)).date().isoformat()
    assert "még semmit" in owner.does("list", fails=True)
    assert not (owner.private / folder.MEMORY).exists()
    assert owner.does("add", "Zoé szereti a dínókat.") == "Megjegyeztem.\n"
    assert owner.does("add", "Zoé szereti a dínókat") == "Ez már megvan.\n"
    assert "hosszú" in owner.does("add", "a" * 500, fails=True)
    assert f"1. Zoé szereti a dínókat ({today})\n" in owner.does("list")
    owner.does("change", "1", "Zoé a sárkányokat szereti")
    assert f"1. Zoé a sárkányokat szereti ({today})\n" in owner.does("list")
    owner.does("delete", "fact", "1")
    assert "Zoé" not in owner.does("list")
    for wrong in (("change", "1", "x"), ("delete", "fact", "1"), ("delete", "note", "1")):
        assert owner.does(*wrong, fails=True) == "Ilyen nincs.\n"


def test_the_owner_reads_and_deletes_what_was_said(
    owner: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = talked(owner.private, "Titkos \x1b[2Jdolog.", "Másik dolog.", "Harmadik.")
    noted(owner.private)
    shown = owner.does("list")
    assert f"{day}, forduló: 3" in shown and "emlék 2. Másik dolog." in shown
    shown = owner.does("day", day)
    assert "\x1b" not in shown and "2. Kérdés: Másik dolog.\n   Válasz: Értem." in shown
    owner.does("delete", "note", "3")
    owner.does("delete", "turn", day, "1")
    shown = owner.does("day", day)
    assert "Titkos" not in shown and "emlék" not in shown and "1. Kérdés: Másik dolog." in shown
    noted(owner.private)
    assert "készülnek" in owner.does("day", day, "again")
    noted(owner.private)
    owner.does("delete", "turn", day, "3", fails=True)
    owner.does("delete", "day", day)
    owner.does("day", day, fails=True)

    owner.does("add", "Zoé hatéves")
    monkeypatch.setattr("builtins.input", lambda _: "nem")
    owner.does("delete", "all", fails=True)
    assert "Zoé" in owner.does("list")
    monkeypatch.setattr("builtins.input", lambda _: "igen")
    owner.does("delete", "all")
    assert "Zoé" not in owner.does("list")


def test_a_delete_tells_its_reach_and_asks(owner: Owner, monkeypatch: pytest.MonkeyPatch) -> None:
    day = talked(owner.private, "Zoé szereti a dínókat.", "Másik dolog.", "Zoé dínókat szereti?")
    noted(owner.private)
    owner.does("add", "Zoé szereti a dínókat")
    before = owner.does("list")
    for what, reach in (
        (("fact", "1"), "2 forduló és 3 rövid emlék"),
        (("note", "2"), "0 forduló és 1 rövid emlék"),
        (("turn", day, "2"), "1 forduló és 3 rövid emlék"),
        (("day", day), "3 forduló és 3 rövid emlék"),
        (("all",), "3 forduló és 3 rövid emlék"),
    ):
        for answer in ("", "nem", "IGEN"):
            monkeypatch.setattr("builtins.input", lambda _, answer=answer: answer)
            shown = owner.does("delete", *what, fails=True)
            assert reach in shown and "Nem törlődött semmi." in shown
    assert owner.does("list") == before
    monkeypatch.setattr("builtins.input", lambda _: "igen")
    owner.does("delete", "fact", "1")
    assert f"{day}, forduló: 1" in owner.does("list")


def test_what_is_refused(
    owner: Owner, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    owner.does("add", "Zoé hatéves")
    for word in ("delete", "what", "add"):
        assert "Használat" in owner.does(word, fails=True)
    for words in (("day", "tegnap"), ("day", "20300301"), ("delete", "fact", "-1")):
        owner.does(*words, fails=True)
    today = time.strftime("%Y-%m-%d")
    assert "még tart" in owner.does("day", today, "again", fails=True)

    async def running() -> str:
        async with opened(str(owner.private / folder.MEMORY), lambda _: None):
            return await asyncio.to_thread(owner.does, "list", fails=True)

    assert "A szerver éppen fut" in aside(lambda: asyncio.run(running()))
    monkeypatch.setattr(memory, "on_terminal", lambda: False)
    assert "terminálban" in owner.does("list", fails=True)
    assert memory.main(["--help"]) == 0 and memory.main([]) == 2
    assert "Ctrl-C" in capsys.readouterr().out
