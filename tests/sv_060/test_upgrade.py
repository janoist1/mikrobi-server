"""Files of older versions, with what was in them."""

import sqlite3
from json import dumps
from pathlib import Path
from zlib import compress

import pytest

from mikrobi.memory.context.family import Forgotten
from mikrobi.storage.schema import MIGRATIONS
from mikrobi.storage.store import FILE
from tests.sv_060.home import DAY, ONE, Home, Model


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [2, 3, 4])
async def test_an_older_file_keeps_its_rows(tmp_path: Path, version: int) -> None:
    home = Home(tmp_path / "data")
    path = home.folder / FILE
    path.touch(0o600)
    file = sqlite3.connect(path)
    for statement in (sql for step in MIGRATIONS[:version] for sql in step):
        file.execute(statement)
    file.execute(f"PRAGMA user_version = {version}")
    at_ms = int(home.now.timestamp() * 1_000)
    file.execute(
        "INSERT INTO turns (household, device, id, day, at_ms, question, answer)"
        " VALUES ('h1', 'd1', 'a', ?, ?, 'Zoé szereti a dínókat.', 'De jó!')",
        (DAY, at_ms),
    )
    old = [["old", at_ms - 7 * 86_400_000, "Mesélj!", "Volt egy róka."]]
    file.execute(
        "INSERT INTO days (household, device, day, turns) VALUES ('h1', 'd1', '2030-02-01', ?)",
        (compress(dumps(old).encode()),),
    )
    if version >= 3:
        file.execute(
            "INSERT INTO asked (household, device, kind, solution)"
            " VALUES ('h1', '*', 'találós', 'sapka')"
        )
    file.commit()
    file.close()
    home.later(1)
    for _ in range(2):
        async with home.start() as run:
            assert await run.turns() == ["old", "a"]
            (archived,) = await run.memories[ONE].read("2030-02-01")
            assert (archived.id, archived.own) == ("old", "Volt egy róka.")
            assert run.asked["h1"].latest("találós") == (("sapka",) if version >= 3 else ())
    async with home.start() as run:
        assert await run.ours.digest(Model())
        assert await run.notes() == [(DAY, "Zoé szereti a dínókat.")]
        assert await run.ours.add("Zoé hatéves") == (True, "Zoé hatéves")
        assert await run.ours.forget("Zoé szereti a dínókat") is Forgotten.DONE
        assert await run.turns() == ["old"] and await run.notes() == []
    file = sqlite3.connect(path)
    assert file.execute("PRAGMA user_version").fetchone() == (len(MIGRATIONS),) == (5,)
    file.close()
