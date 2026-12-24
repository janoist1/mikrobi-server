"""What counts as an order to the memory, and what is said about it."""

from pathlib import Path

import pytest

from mikrobi.memory.context.commands import FAILED, FORGOTTEN, REJECTED, Order, commands, order
from mikrobi.memory.context.family import FACT_CHARS, Forgotten
from mikrobi.storage.store import StorageError
from tests.sv_060.home import Home

REMEMBER, FORGET = Order.REMEMBER, Order.FORGET


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Jegyezd meg, hogy Zoé szereti a dínókat.", (REMEMBER, "Zoé szereti a dínókat.")),
        ("Robi, légyszi jegyezd meg hogy a kutya Bodri", (REMEMBER, "a kutya Bodri")),
        ("jegyezd fel kérlek, hogy X-Y jön", (REMEMBER, "X-Y jön")),
        ("Hé Mikrobi! Felejtsd el, hogy félek a sötétben!", (FORGET, "félek a sötétben!")),
        ("felejtsd el, kérlek, hogy hogy hívnak", (FORGET, "hogy hívnak")),
        ("Ne felejtsd el, hogy holnap jövünk!", None),
        ("Azt mondta, jegyezd meg, hogy hideg van.", None),
        ("Jegyezd meg, hogy", None),
        ("Jegyezd meg, hogy ...", None),
        ("Jegyezd meg ezt!", None),
        ("Felejtsd el!", None),
        ("jegyezd", None),
        ("", None),
    ],
)
def test_orders(text: str, found: tuple[Order, str] | None) -> None:
    assert order(text) == found


@pytest.mark.asyncio
async def test_what_the_robot_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dropped: list[bool] = []
    async with Home(tmp_path / "data").start() as run:
        command = commands(run.ours, lambda: dropped.append(True))

        async def hear(text: str) -> str:
            work = command(text)
            assert work is not None
            return await work

        assert command("Mi újság?") is None
        assert await hear("Jegyezd meg, hogy Zoé hatéves.") == "Megjegyeztem: Zoé hatéves."
        assert await hear("Jegyezd meg, hogy Zoé hatéves!") == "Ezt már tudom."
        assert await hear(f"Jegyezd meg, hogy {'a' * (FACT_CHARS + 1)}") == REJECTED["LONG"]
        assert await hear("Felejtsd el, hogy Zoé") == FORGOTTEN[Forgotten.UNCLEAR]
        assert await hear("Felejtsd el, hogy Zoé ötéves") == FORGOTTEN[Forgotten.UNKNOWN]
        assert dropped == []

        async def full(*_: object) -> None:
            raise StorageError("SQLITE_FULL")

        with monkeypatch.context() as patch:
            patch.setattr(run.store, "run", full)
            assert await hear("Jegyezd meg, hogy esik") == FAILED[REMEMBER]
            assert await hear("Felejtsd el, hogy Zoé hatéves") == FAILED[FORGET]
        assert dropped == [] and len(run.ours.facts) == 1
        assert await hear("Felejtsd el, hogy Zoé hatéves") == FORGOTTEN[Forgotten.DONE]
        assert dropped == [True] and run.ours.facts == []
