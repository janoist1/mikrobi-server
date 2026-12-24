"""What stands between a question and its answer, counted and not timed."""

from collections.abc import Callable
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from addon.v1 import talk
from mikrobi.memory.context.family import HOUSE
from mikrobi.storage.store import Place, Rows, Store, opened
from tests.integration.v1.rig import Tls, lab
from tests.integration.v1.test_talk import turn
from tests.sv_032.house import configure, fake_home
from tests.sv_076.measure import DEVICES, QUESTIONS, Brain, fixed

pytestmark = pytest.mark.asyncio


async def test_a_short_question_waits_for_nothing_and_keeps_its_prefix(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With everything on: no store, no home, and what changes stands after what does not."""
    waited: list[str] = []
    run, times = Store.run, count()

    async def counted[T](store: Store, place: Place, work: Callable[[Rows], T]) -> T:
        waited.append(place.device)
        return await run(store, place, work)

    monkeypatch.setattr(talk, "today", lambda now, question: f"Most {next(times)} perc van.")
    brains: list[Brain] = []
    heard = [""]
    async with fake_home() as home:
        data = configure(tmp_path / "data", home.url, toml=DEVICES)
        async with opened(str(data), waited.append) as store:
            await store.run(
                Place("h1", HOUSE),
                lambda rows: rows.insert("facts", day="2020-01-01", text="kék a kocka"),
            )
        providers = fixed(brains, heard)
        async with lab(
            loopback_tls, monkeypatch, providers=providers, data=data, home=data
        ) as room:
            robot = room.robot()
            await room.connect(robot)
            robot.tell("capabilities", revision=1, tools=["status", "volume"])
            await room.rest()
            monkeypatch.setattr(Store, "run", counted)
            for question in QUESTIONS[:3]:
                heard[0] = question
                await turn(room, robot)
            monkeypatch.setattr(Store, "run", run)
        assert waited == [] and home.reads == 0 and home.asked == []
    bodies: list[dict[str, Any]] = [body for _, body in brains[0].requests]
    assert [body["messages"][-1]["content"] for body in bodies] == [*QUESTIONS[:3]]
    for before, after in zip(bodies, bodies[1:], strict=False):
        assert before["tools"] == after["tools"] != []
        (who, known, now, _), (same, longer, later, _) = before["messages"], after["messages"]
        assert who == same and who["role"] == "system"
        assert "kék a kocka" in known["content"]
        assert longer["content"].startswith(known["content"]), "only the end may grow"
        assert now["content"] != later["content"]
