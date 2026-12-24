"""What the pages show, on the whole server with two households."""

import asyncio
import re
import time
from base64 import b64encode
from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from html import unescape
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from addon.supervisor import status
from addon.supervisor.family import FOUND
from addon.supervisor.page import CSS, HEADERS, Html, joined, tag
from mikrobi.memory.history.memory import Memory, SpokenTurn
from mikrobi.runtime import diagnostics
from mikrobi.storage.store import Place, Rows, StorageError, Store
from tests.integration.v1.rig import SECOND, Tls
from tests.pr_030.private import until
from tests.sv_026.ingress import Family, Parent, living

DAY_MS = 86_400_000
EVIL = "<script>alert('x')</script><img src=x onerror=\"y\">&amp;"


def test_text_never_becomes_markup() -> None:
    made = tag("p", EVIL, tag("b", "ok"), title=EVIL, hidden=True, id=False)
    assert "<script" not in made and "<img" not in made
    assert made.count('"') == 2 and made.endswith("<b>ok</b></p>") and " hidden>" in made
    assert joined("<", Html("<br>")) == "&lt;<br>"
    assert joined(tag("b", "a") + tag("b", "c")).startswith("&lt;"), "only a tag makes markup"


@pytest.mark.asyncio
async def test_the_policy_allows_only_our_own_style(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    policy = HEADERS["Content-Security-Policy"]
    assert "unsafe" not in policy and "script-src" not in policy and "http" not in policy
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        for path in ("", "conversations", "memory"):
            text = await home.parent.get(path)
            (css,) = re.findall("<style>(.*?)</style>", text, re.S)
            assert b64encode(sha256(css.encode()).digest()).decode() in policy
            links = re.findall(r'(?:href|src|action|formaction)="([^"]*)"', text)
            assert links and not any(link.startswith(("/", "http")) for link in links)
            assert "<script" not in text and " style=" not in text


@pytest.mark.asyncio
async def test_a_robot_comes_sleeps_and_goes(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        room, parent = home.room, home.parent

        async def shown() -> str:
            await parent.get()
            return parent.shown

        assert "Mikrobi Állapot a szerver indulása óta nem jelentkezett" in await shown()
        other = room.robot(1)
        await room.connect(other)
        assert "nem jelentkezett" in await shown(), "a robot of the other household"
        robot = room.robot()
        await room.connect(robot, build="alpha-7")
        assert "kapcsolódva Változat alpha-7 Hangerő nem ismert" in await shown()
        robot.tell("capabilities", revision=1, tools=["status", "volume"])
        await room.rest()
        assert "Hangerő 40% Akkumulátor nem ismert" in await shown()
        robot.state |= {"battery": 81, "charging": True}
        assert "Hangerő 40% Akkumulátor 81%, tölt" in await shown()
        robot.state |= {"charging": False}
        assert "Akkumulátor 81% " in await shown()
        for reason, state in (("sleep", "alszik"), ("shutdown", "nem elérhető")):
            robot.tell("goodbye", reason=reason)
            await room.until(lambda: len(room.listener.connections) == 1)
            assert f"Állapot {state} Utoljára itt volt 20" in await shown()
            await room.connect(robot)
            assert "Állapot kapcsolódva" in await shown()
        robot.cut()
        await room.until(lambda: len(room.listener.connections) == 1)
        assert "Állapot nem elérhető" in await shown()


@pytest.mark.asyncio
async def test_a_robot_that_does_not_answer_holds_the_page_two_seconds(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        robot = home.room.robot()
        await home.room.connect(robot)
        robot.tell("capabilities", revision=1, tools=["status"])
        await home.room.rest()
        robot.log.clear()
        monkeypatch.setattr(robot, "tell", lambda *_, **__: None)
        asking = asyncio.create_task(home.parent.get())
        await until(lambda: robot.log != [])
        await home.room.run(3 * SECOND)
        assert "Hangerő" in await asking and "Hangerő nem ismert" in home.parent.shown


@pytest.mark.asyncio
async def test_faults_are_counts_and_words(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(diagnostics, "write", lambda *_: 0)
    monkeypatch.setattr(status, "tally", diagnostics.tally)
    diagnostics.tally.clear()
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        await home.parent.get()
        assert "óta egy sem" in home.parent.shown
        for _ in range(2):
            diagnostics.report("storage_failed", error="SQLITE_FULL")
        diagnostics.report("ready")
        await home.parent.get()
        assert "beolvasni 2 alkalommal, utoljára 20" in home.parent.shown
        assert "SQLITE" not in home.parent.text and "ready" not in home.parent.text


@pytest.mark.asyncio
async def test_a_day_of_a_robot(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data", devices=2) as home:
        parent = home.parent
        await parent.get("conversations")
        assert "Még nincs beszélgetés." in parent.shown
        now = int(time.time() * 1_000)
        old = datetime.fromtimestamp(now / 1_000 - 9 * 86_400, ZoneInfo("Europe/Budapest"))
        home.say("old", "Mi volt régen?", "Sok dinó.", at=now - 9 * DAY_MS)
        home.say("a", EVIL, EVIL)
        home.say("b", "Hallasz?")
        home.say("c", "A második roboté.", robot=1)
        home.say("d", "A szomszédé.", robot=2)
        await parent.get("conversations")
        assert "Mikrobi 1, 20" in parent.shown and EVIL in parent.shown
        assert "<script" not in parent.text and "<img" not in parent.text
        assert "Kérdés: Hallasz? Mikrobi: (nem hallatszott)" in parent.shown
        assert "régen" not in parent.text and "roboté" not in parent.text
        assert re.findall('value="(h[^"]*)"(?: selected)?>', parent.text)[:2] == ["h1d1", "h1d2"]
        assert "h2d1" not in parent.text
        day = f"{old:%Y-%m-%d}"
        await parent.get(f"conversations?robot=h1d1&day={day}")
        assert f"{day} {old:%H:%M} Kérdés: Mi volt régen?" in f"{day} {parent.shown}"
        await parent.get("conversations?robot=h1d2")
        assert "A második roboté." in parent.shown
        for foreign in ("h2d1", "*", ""):
            await parent.get(f"conversations?robot={foreign}")
            assert parent.status == 404 and "szomszéd" not in parent.text


@pytest.mark.asyncio
async def test_search_finds_words_whatever_their_accents(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data", devices=2) as home:
        parent, now = home.parent, int(time.time() * 1_000)
        home.say("old", "Szereted a SÁRKÁNYOKAT?", at=now - 9 * DAY_MS)
        home.say("a", "Mi az ott?", "Egy sárkányfű.")
        home.say("b", "Nem találod.", robot=1)
        home.say("c", "Sárkány a szomszédban.", robot=2)
        await parent.get("conversations")
        await parent.post("conversations", words="  sarkany ")
        assert "2 találat" in parent.shown and "szomszéd" not in parent.text
        assert parent.shown.index("sárkányfű") < parent.shown.index("SÁRKÁNYOKAT")
        await parent.post("conversations", words="?!")
        assert "0 találat" in parent.shown
        for number in range(FOUND + 5):
            home.say(f"n{number}", f"Hal {number}.")
        await parent.post("conversations", words="hal")
        assert f"A legújabb {FOUND} találat" in parent.shown
        assert parent.text.count("<article>") == FOUND


@pytest.mark.asyncio
async def test_a_new_search_stops_the_one_before_it(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        parent, now, read = home.parent, int(time.time() * 1_000), Memory.read
        for day in range(20):
            home.say(f"d{day}", "Hal?", at=now - day * DAY_MS)
        await parent.get("conversations")
        reads, hold = 0, asyncio.Event()

        async def slow(self: Memory, *asked: Any) -> list[SpokenTurn]:
            nonlocal reads
            reads += 1
            if reads <= 3:
                await hold.wait()
            return await read(self, *asked)

        monkeypatch.setattr(Memory, "read", slow)
        token = parent.token
        older = []
        for count in range(1, 4):
            other = Parent(parent.client, parent.base)
            older.append(asyncio.create_task(other.post("conversations", token=token, words="hal")))
            await until(lambda count=count: reads == count)  # type: ignore[misc]
        await parent.post("conversations", words="hal")
        hold.set()
        assert "20 találat" in parent.shown
        for text in await asyncio.gather(*older):
            assert "Újabb keresés indult" in text and "találat" not in text
        assert reads == 3 + 20


@pytest.mark.asyncio
async def test_a_fact_said_meanwhile_waits_for_one_day_only(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The reach of a fact is counted over every day that is stored."""
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        now, order = int(time.time() * 1_000), list[str]()
        memory = home.room.listener.shared.memories[Place("h1", "h1d1")]
        for day in range(4):
            home.say(f"d{day}", "Hal?", at=now - day * DAY_MS)
        await memory.days()

        def says(turn: SpokenTurn) -> bool:
            if not order:
                memory._store.post(Place("h1", "*"), lambda rows: order.append("fact"))
            order.append(turn.id)
            return True

        assert len(await memory.saying(says)) == 4
        assert order[1:3] == ["fact", "d2"]


def test_the_red_of_a_deletion_is_readable_on_light_and_on_dark() -> None:
    def light(colour: str) -> float:
        parts = [int(colour[at : at + 2], 16) / 255 for at in (0, 2, 4)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return sum(c * share for c, share in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))

    found = re.findall(r"\.danger\{color:#(\w+);", CSS)
    # The lightest dark ground among the browsers is that of Safari.
    for red, ground in zip(found, ("ffffff", "1e1e1e"), strict=True):
        red = red if len(red) == 6 else "".join(2 * c for c in red)
        high, low = sorted((light(red), light(ground)), reverse=True)
        assert (high + 0.05) / (low + 0.05) >= 4.5, (red, ground)


async def noted(home: Family, robot: str, day: str, text: str) -> None:
    def work(rows: Rows) -> None:
        rows.insert("notes", day=day, rank=0, text=text)

    context = home.room.listener.shared.families.of(robot[:2])
    assert context is not None
    place = Place(robot[:2], robot)
    await context._store.run(place, work)
    await context._load_notes(place)


@pytest.mark.asyncio
async def test_what_mikrobi_remembers(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        parent, families = home.parent, home.room.listener.shared.families
        await parent.get("memory")
        assert "Még semmit." in parent.shown and "Még egy sincs." in parent.shown
        ours, theirs = families.of("h1"), families.of("h2")
        assert ours and theirs
        await ours.add(EVIL)
        await theirs.add("A szomszéd kutyája Folti")
        await noted(home, "h1d1", "2030-01-01", "Sárkányt rajzoltak.")
        await noted(home, "h2d1", "2030-01-01", "A szomszéd elutazott.")
        await parent.get("memory")
        assert "alert('x')" in unescape(parent.text) and "<script" not in parent.text
        assert "2030-01-01, Mikrobi" in parent.shown and "Sárkányt rajzoltak." in parent.text
        assert "szomszéd" not in parent.text


@pytest.mark.asyncio
async def test_a_store_that_fails_tells_no_detail(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def fails[T](self: Store, place: Place, work: Callable[[Rows], T]) -> T:
        raise StorageError("SQLITE_IOERR")

    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        with monkeypatch.context() as patch:
            patch.setattr(Store, "run", fails)
            await home.parent.get("conversations")
        assert home.parent.status == 500 and "SQLITE" not in home.parent.text
