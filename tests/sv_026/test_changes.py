"""Deleting and correcting through the page: confirmed, in one household only, and really gone."""

import asyncio
import re
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mikrobi.dialogue.prompt import Prompt
from mikrobi.memory.context.family import Context, Reach
from mikrobi.memory.history.memory import Memory
from mikrobi.runtime import diagnostics
from mikrobi.storage.store import FILE, Place, Rows, StorageError, Store
from tests.integration.v1.rig import Tls
from tests.integration.v1.test_talk import again, scripted, turn
from tests.sv_026.ingress import Family, Parent, living
from tests.sv_026.test_pages import DAY_MS, noted

pytestmark = pytest.mark.asyncio
SECRET, OTHER = "Hol van a kunyhónk kulcsa?", "Mi az a Hold?"


def stored(data: Path) -> dict[str, int]:
    with sqlite3.connect(data / FILE) as file:
        tables = ("turns", "days", "facts", "notes", "asked")
        return {name: file.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in tables}


def buttons(parent: Parent) -> list[dict[str, str]]:
    """The hidden fields of each form on the page, as a browser would send them."""
    found = []
    for form in re.findall(r"<form.*?</form>", parent.text, re.S):
        fields = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form))
        if "what" in fields:
            found.append(fields)
    return found


async def confirmed(parent: Parent, **fields: str) -> None:
    await parent.post("delete", **fields)
    assert parent.status == 200 and "Biztosan törlöd?" in parent.shown, parent.shown
    (form,) = buttons(parent)
    await parent.post("delete", **form)
    assert parent.status == 200 and "Törölve." in parent.shown, parent.shown


def context(home: Family, household: str = "h1") -> Context:
    found = home.room.listener.shared.families.of(household)
    assert found is not None
    return found


@pytest.mark.parametrize("reconnects", ["no", "before", "after"])
async def test_a_deleted_turn_is_in_no_later_prompt(
    reconnects: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said, data = scripted(prompts, OTHER, SECRET, "Miért?", "Hogyan?"), tmp_path / "data"
    async with living(loopback_tls, monkeypatch, data, providers=said) as home:
        room, parent, robot = home.room, home.parent, home.room.robot()
        await room.connect(robot)
        await turn(room, robot)
        await turn(room, robot)
        if reconnects == "before":  # Only the record of 60 seconds has it now, beside the store.
            old = room.served(robot)
            robot.cut()
            await room.until(lambda: old not in room.listener.connections)
        await parent.get("conversations")
        (fields,) = [f for f in buttons(parent) if f["what"] == "turn"][1:]
        await parent.post("delete", **fields)
        assert SECRET in parent.shown and stored(data)["turns"] == 2, "nothing is gone yet"
        await confirmed(parent, **fields)
        assert SECRET not in parent.text and OTHER in parent.shown
        if reconnects == "before":
            assert await room.connect(robot, resume=True) == "context"
        if reconnects == "after":
            assert await again(room, robot) == "context"
        await turn(room, robot)
        assert SECRET in prompts[1].text and OTHER in prompts[2].context
        assert "kunyhó" not in prompts[2].context
        await parent.post("delete", **fields, confirmed="yes")
        assert parent.status == 404, "it is gone already"
        assert b"kunyh" not in (data / FILE).read_bytes()
    async with living(loopback_tls, monkeypatch, data, providers=said) as home:
        robot = home.room.robot()
        await home.room.connect(robot)
        await turn(home.room, robot)
        assert OTHER in prompts[3].context and "kunyhó" not in prompts[3].context


async def test_a_turn_deleted_while_it_plays_stays_deleted(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said, data = scripted(prompts, SECRET, "Miért?"), tmp_path / "data"
    async with living(loopback_tls, monkeypatch, data, providers=said) as home:
        room, robot = home.room, home.room.robot()
        await room.connect(robot)
        await room.ask(robot, "manual")
        await room.until(lambda: "media_begin" in robot.flow)
        await home.parent.get("conversations")
        await confirmed(home.parent, **buttons(home.parent)[0])
        await room.finish(robot)
        assert stored(data)["turns"] == 0
        assert await again(room, robot) == "context"
        await turn(room, robot)
        assert prompts[1].context == ""


@pytest.mark.parametrize("when", ["playing", "between"])
async def test_deleting_an_old_turn_keeps_the_running_conversation(
    when: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said, old = scripted(prompts, OTHER, "Mesélj a sárkányról!", "És aztán?"), 5 * DAY_MS
    async with living(loopback_tls, monkeypatch, tmp_path / "data", providers=said) as home:
        room, parent, robot = home.room, home.parent, home.room.robot()
        home.say("old", SECRET, "Itt.", at=int(time.time() * 1_000) - old)
        (day,) = await room.listener.shared.memories[Place("h1", "h1d1")].days()
        await room.connect(robot)
        await turn(room, robot)
        await room.ask(robot, "manual")
        if when == "playing":
            await room.until(lambda: "media_begin" in robot.flow)
        else:
            await room.finish(robot)
        await parent.get(f"conversations?robot=h1d1&day={day}")
        await confirmed(parent, **buttons(parent)[0])
        if when == "playing":
            await room.finish(robot)
        await turn(room, robot)
        assert prompts[2].context.count("sárkány") == 1 and OTHER in prompts[2].context
        assert "kunyhó" not in prompts[2].context


async def test_no_more_goes_than_was_told(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = tmp_path / "data"

    async def told(what: str) -> dict[str, str]:
        await parent.get("memory" if what in ("fact", "note") else "conversations")
        fields = next(fields for fields in buttons(parent) if fields["what"] == what)
        await parent.post("delete", **fields)
        (form,) = buttons(parent)
        return form

    async def asked_again(form: dict[str, str]) -> None:
        await ours.reach("")  # All that was posted is in the file.
        before = stored(data)
        await parent.post("delete", **form)
        assert "Biztosan törlöd?" in parent.shown and "Közben változott" in parent.shown
        assert stored(data) == before
        (new,) = buttons(parent)
        assert new["confirmed"] != form["confirmed"]

    async with living(loopback_tls, monkeypatch, data) as home:
        parent, ours = home.parent, context(home)
        home.say("a", SECRET, "Itt.")
        form = await told("day")
        await asked_again(form | {"confirmed": "yes"})
        home.say("b", OTHER)
        await asked_again(form)
        assert "2 forduló" in parent.shown

        form = await told("all")
        home.say("c", OTHER)
        await asked_again(form)
        form = await told("all")
        await ours.add("Zoé szereti a dínókat")
        await asked_again(form)

        form = await told("fact")
        home.say("d", "Bence imádja a focilabdát?", "Igen.")
        await ours.change(ours.facts[0].n, "Bence imádja a focilabdát")
        await asked_again(form)
        assert "Bence" in parent.shown and "1 forduló" in parent.shown

        await noted(home, "h1d1", ours._today(), "Kunyhót építettek.")
        form = await told("note")
        (note,) = await ours.notes(Place("h1", "h1d1"))
        await ours.change_note(Place("h1", "h1d1"), note.n, "Hajót építettek.")
        await asked_again(form)

        # A turn for a deleted one: as many as before, but not the same.
        form = await told("day")
        await ours.delete_turn(Place("h1", "h1d1"), ours._today(), "a")
        home.say("e", OTHER)
        await noted(home, "h1d1", ours._today(), "Hajót építettek.")
        await asked_again(form)

        (form,) = buttons(parent)
        await parent.post("delete", **form)
        assert "Törölve." in parent.shown and stored(data)["turns"] == 0


async def test_a_fact_corrected_while_its_reach_is_counted_stays(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        parent, ours, reach = home.parent, context(home), Context.reach
        await ours.add("Zoé szereti a dínókat")
        await parent.get("memory")
        await parent.post("delete", **buttons(parent)[0])
        (form,) = buttons(parent)

        async def slow(self: Context, *statements: str) -> Reach:
            await self.change(self.facts[0].n, "Bence imádja a focilabdát")
            return await reach(self, *statements)

        monkeypatch.setattr(Context, "reach", slow)
        await parent.post("delete", **form)
        assert "Közben változott" in parent.shown and len(ours.facts) == 1


@pytest.mark.parametrize("what", ["fact", "turn", "all"])
@pytest.mark.parametrize("fails", [False, True])
async def test_the_next_turn_does_not_wait_for_the_store(
    what: str, fails: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The deletion of a large store takes seconds. No prompt has the text meanwhile."""
    prompts: list[Prompt] = []
    begun, go_on, run = asyncio.Event(), asyncio.Event(), Store.run

    async def slow[T](self: Store, place: Place, work: Callable[[Rows], T]) -> T:
        if "delete" in work.__qualname__:
            begun.set()
            await go_on.wait()
            if fails:
                raise StorageError("SQLITE_FULL")
        return await run(self, place, work)

    said = scripted(prompts, "Zoé szereti a dínókat, tudod?", OTHER, "Miért?")
    async with living(
        loopback_tls, monkeypatch, tmp_path / "data", devices=2, providers=said
    ) as home:
        room, parent, ours = home.room, home.parent, context(home)
        # The other robot is the last one that the deletion reaches.
        index = 0 if what == "turn" else 1
        robot = room.robot(index)
        await ours.add("Zoé szereti a dínókat")
        await noted(home, f"h1d{index + 1}", "2026-01-01", "Zoé dínót rajzolt.")
        monkeypatch.setattr(Memory, "today", lambda self: "2026-01-02")
        await ours.load()
        await room.connect(robot)
        await turn(room, robot)
        await parent.get("memory" if what == "fact" else "conversations")
        await parent.post("delete", **[f for f in buttons(parent) if f["what"] == what][0])
        (form,) = buttons(parent)
        with monkeypatch.context() as patch:
            patch.setattr(Store, "run", slow)
            deletion = asyncio.create_task(parent.post("delete", **form))
            await begun.wait()
            await turn(room, robot)
            told = prompts[1].context.replace(ours.facts[0].text if what == "turn" else "-", "")
            assert "dínó" not in told, "while the store works"
            go_on.set()
            await deletion
        assert parent.status == (500 if fails else 200)
        assert len(ours.facts) == (1 if fails or what == "turn" else 0), "it can be tried again"


async def test_a_day_and_everything(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    async with living(loopback_tls, monkeypatch, data, devices=2) as home:
        parent, ours, theirs = home.parent, context(home), context(home, "h2")
        today = ours._today()
        for robot in range(3):
            home.say(f"t{robot}", SECRET, "Itt.", robot=robot)
            home.say(f"o{robot}", OTHER, at=int(time.time() * 1_000) - DAY_MS, robot=robot)
        await noted(home, "h1d1", today, "Kunyhót építettek.")
        await noted(home, "h1d2", today, "Kulcsot kerestek.")
        await ours.add("Zoé szereti a dínókat")
        await theirs.add("Bence szereti a halakat")
        ours._asked.add("riddle", "kulcs")
        await parent.get(f"conversations?robot=h1d1&day={today}")
        (day,) = [fields for fields in buttons(parent) if fields["what"] == "day"]
        await parent.post("delete", **day)
        assert "1 forduló. A nap rövid emlékei is törlődnek: 1." in parent.shown
        await confirmed(parent, **day)
        assert stored(data) == {"turns": 5, "days": 0, "facts": 2, "notes": 1, "asked": 1}
        everything = buttons(parent)[-1]
        await parent.post("delete", **everything)
        assert "(3 forduló)" in parent.shown and "a 1 megjegyzett dolog" in parent.shown
        await confirmed(parent, **everything)
        assert stored(data) == {"turns": 2, "days": 0, "facts": 1, "notes": 0, "asked": 0}
        assert [fact.text for fact in theirs.facts] == ["Bence szereti a halakat"]


async def test_facts_and_notes(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said, data = scripted(prompts), tmp_path / "data"
    async with living(loopback_tls, monkeypatch, data, providers=said) as home:
        room, parent, robot = home.room, home.parent, home.room.robot()
        place = Place("h1", "h1d1")
        await context(home).add("Zoé szereti a dínókat")
        await noted(home, "h1d1", "2026-01-01", "Sárkányt rajzoltak.")
        monkeypatch.setattr(Memory, "today", lambda self: "2026-01-02")
        home.say("a", "Tudod, hogy Zoé a dínókat szereti?", "Tudom.")
        await room.connect(robot)
        await parent.get("memory")
        fact, note = buttons(parent)
        await parent.post("change", **fact, text=" Zoé a sárkányokat\nszereti. ")
        assert "Kijavítva." in parent.shown and "Zoé a sárkányokat szereti" in parent.text
        await parent.post("change", **note, text="Hajót rajzoltak.")
        assert parent.status == 200
        await turn(room, robot)
        assert "Zoé a sárkányokat szereti" in prompts[0].context
        assert "tegnap: Hajót rajzoltak" in prompts[0].context
        for text, told in (("?!", "nincs megjegyezhető"), ("a" * 161, "túl hosszú")):
            for fields in (fact, note):
                await parent.get("memory")
                await parent.post("change", **fields, text=text)
                assert parent.status == 400 and told in parent.shown
        await parent.get("memory")
        await parent.post("change", **fact, text="Zoé szereti a dínókat")
        await parent.post("delete", **fact)
        assert "1 forduló és 0 rövid emlék" in parent.shown
        await confirmed(parent, **fact)
        await confirmed(parent, **note)
        assert context(home).facts == [] and await context(home).notes(place) == []
        await turn(room, robot)
        assert "Zoé" not in prompts[1].context and "Hajó" not in prompts[1].context


async def test_nothing_of_another_household_can_be_named(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    async with living(loopback_tls, monkeypatch, data) as home:
        parent, theirs = home.parent, context(home, "h2")
        home.say("mine", OTHER)
        home.say("foreign", SECRET, robot=1)
        day = theirs._today()
        await theirs.add("Bence szereti a halakat")
        await noted(home, "h2d1", day, "Kunyhót építettek.")
        fact, note = str(theirs.facts[0].n), str((await theirs.notes(Place("h2", "h2d1")))[0].n)
        before = stored(data)
        await parent.get("conversations")
        token = buttons(parent)[0]["token"]
        tries: list[dict[str, str]] = [
            {"what": "turn", "robot": "h2d1", "day": day, "id": "foreign"},
            {"what": "turn", "robot": "h1d1", "day": day, "id": "foreign"},
            {"what": "day", "robot": "h2d1", "day": day},
            {"what": "day", "robot": "h1d1", "day": "1999-01-01"},
            {"what": "fact", "n": fact},
            {"what": "note", "robot": "h1d1", "n": note},
            {"what": "note", "robot": "h2d1", "n": note},
            {"what": "fact", "n": "-1"},
            {"what": "fact", "n": "²"},
            {"what": "fact", "n": "9" * 30},
            {"what": "else", "robot": "h1d1", "day": day},
            {"what": "else", "robot": "h1d1", "n": "1"},
            {},
        ]
        for fields in tries:
            for path in ("delete", "change"):
                await parent.post(path, **fields, token=token, confirmed="yes", text="Új szöveg")
                assert parent.status == 404 and "kunyhó" not in parent.text.lower(), (path, fields)
        assert stored(data) == before
        assert [fact.text for fact in theirs.facts] == ["Bence szereti a halakat"]


async def test_a_change_needs_a_post_with_the_token(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    async with living(loopback_tls, monkeypatch, data) as home:
        parent = home.parent
        home.say("a", SECRET)
        await parent.get("conversations")
        fields = buttons(parent)[0] | {"confirmed": "yes"}
        await parent.post("delete", **fields | {"token": "0" * 64})
        assert parent.status == 403
        parent.headers = {"Sec-Fetch-Site": "cross-site"}
        await parent.post("delete", **fields)
        assert parent.status == 403
        parent.headers = {}
        async with parent.client.get(parent.base + "delete", params=fields) as reply:
            assert reply.status == 405
        assert stored(data)["turns"] == 1


async def test_a_deletion_ends_although_the_page_stops(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Cancelled at its first step. The listener waits for the rest before the store closes."""
    data, begun, go_on = tmp_path / "data", asyncio.Event(), asyncio.Event()
    delete_all = Memory.delete_all

    async def slow(self: Memory) -> None:
        begun.set()
        await go_on.wait()
        await delete_all(self)

    monkeypatch.setattr(Memory, "delete_all", slow)
    async with living(loopback_tls, monkeypatch, data) as home:
        home.say("a", SECRET)
        await context(home).add("Zoé szereti a dínókat")
        work = asyncio.create_task(context(home).delete_everything())
        await begun.wait()
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        asyncio.get_running_loop().call_soon(go_on.set)
    assert stored(data) == {"turns": 0, "days": 0, "facts": 0, "notes": 0, "asked": 0}


async def test_a_deletion_that_fails_keeps_no_text_in_a_conversation(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        home.say("a", SECRET)
        gone: list[Place] = []
        context(home).gone = gone.append
        await home.parent.get("conversations")
        await home.parent.post("delete", **buttons(home.parent)[0])
        (form,) = buttons(home.parent)
        run = Store.run

        async def full[T](self: Store, place: Place, work: Callable[[Rows], T]) -> T:
            if "delete_turn" in work.__qualname__:
                raise StorageError("SQLITE_FULL")
            return await run(self, place, work)

        with monkeypatch.context() as patch:
            patch.setattr(Store, "run", full)
            await home.parent.post("delete", **form)
        assert home.parent.status == 500 and "SQLITE" not in home.parent.text
        assert gone == [Place("h1", "h1d1")] * 2, "at its start and at its end"


async def test_nothing_of_it_is_logged(
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: Any,
    capfd: pytest.CaptureFixture[str],
) -> None:
    lines: list[bytes] = []
    monkeypatch.setattr(diagnostics, "write", lambda _, line: lines.append(line))
    caplog.set_level(0)
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        home.say("a", SECRET)
        await home.parent.get("conversations")
        await home.parent.post("conversations", words="kunyhónk")
        assert "1 találat" in home.parent.shown and "kunyh" not in home.parent.base
        await confirmed(home.parent, **buttons(home.parent)[0])
    told = caplog.text + b"".join(lines).decode() + "".join(capfd.readouterr())
    assert "kunyh" not in told and "Hol van" not in told
