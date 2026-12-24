"""What counts as an order to the memory, and what is said about it."""

from pathlib import Path

import pytest

from mikrobi.memory.context.commands import FAILED, FORGOTTEN, HOW, REJECTED, Order, commands, order
from mikrobi.memory.context.family import FACT_CHARS, Forgotten
from mikrobi.storage.store import StorageError
from tests.sv_060.home import Home
from tests.sv_060.sentences import ORDERS, OTHERS

REMEMBER, FORGET = Order.REMEMBER, Order.FORGET


@pytest.mark.parametrize(("text", "kind", "about"), ORDERS)
def test_orders(text: str, kind: str, about: str) -> None:
    assert order(text) == (kind, about)


@pytest.mark.parametrize("text", OTHERS)
def test_no_orders(text: str) -> None:
    assert order(text) is None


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
        assert await hear("Felejtsd el, hogy itt vagyok") == FORGOTTEN[Forgotten.UNKNOWN]
        assert await hear("Felejtsd el!") == HOW[FORGET]
        assert await hear("Jegyezd meg ezt!") == HOW[REMEMBER]
        assert await hear("Felejtsd el, hogy Zoé ötéves") == FORGOTTEN[Forgotten.UNKNOWN]
        assert dropped == []

        async def full(*_: object) -> None:
            raise StorageError("SQLITE_FULL")

        with monkeypatch.context() as patch:
            patch.setattr(run.store, "run", full)
            assert await hear("Jegyezd meg, hogy esik") == FAILED[REMEMBER]
            assert await hear("Felejtsd el, hogy Zoé hatéves") == FAILED[FORGET]
        assert dropped, "a part may be gone"
        assert len(run.ours.facts) == 1
        dropped.clear()
        assert await hear("Felejtsd el, hogy Zoé hatéves") == FORGOTTEN[Forgotten.DONE]
        assert dropped and run.ours.facts == []
