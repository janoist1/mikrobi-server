"""One file, one thread, one place per transaction. What a crash leaves is the copied folder."""

import asyncio
import shutil
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from mikrobi.identity.principals import Scope
from mikrobi.storage import store as module
from mikrobi.storage.operations import Outcome, begin, settle
from mikrobi.storage.schema import MIGRATIONS
from mikrobi.storage.store import FILE, MAX_WAITING, Place, Rows, StorageError, opened

pytestmark = pytest.mark.asyncio
HOME, OTHER = Place("h1", "d1"), Place("h2", "d1")
SIBLING = Place("h1", "d2")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    made = tmp_path / "data"
    made.mkdir(mode=0o700)
    return made


def never(reason: str) -> None:
    raise AssertionError(reason)


def add(id: str, result: str = "") -> Callable[[Rows], None]:
    return lambda rows: rows.insert("operations", id=id, request="r", outcome="done", result=result)


def ids(rows: Rows) -> list[object]:
    return [id for (id,) in rows.select("operations", "id", tail="ORDER BY id")]


def crash(folder: Path, name: str) -> Path:
    """The disk as a killed process leaves it."""
    return Path(shutil.copytree(folder, folder.with_name(name)))


async def test_rows_stay_after_a_restart_and_in_their_place(folder: Path) -> None:
    async with opened(str(folder), never) as store:
        for place in (HOME, OTHER, SIBLING):
            await store.run(place, add("same", place.household + place.device))
    async with opened(str(folder), never) as store:

        def change(rows: Rows) -> tuple[int, int]:
            changed = rows.update("operations", {"result": "x"}, "id = ? OR 1", "same")
            return changed, rows.delete("operations", "id = ? OR 1", "same")

        assert await store.run(HOME, change) == (1, 1)
        for place in (OTHER, SIBLING):
            found = await store.run(place, lambda r: r.select("operations", "result", "1 OR 1"))
            assert found == [(place.household + place.device,)]


async def test_a_place_needs_both_names() -> None:
    assert Place.of(Scope("p", "d1", "h1", 7)) == HOME and repr(HOME) == "Place(redacted)"
    wrong: list[tuple[object, object]] = [("", "d"), ("h", ""), (None, "d"), ("h", None)]
    for household, device in wrong:
        with pytest.raises(ValueError):
            Place(household, device)  # type: ignore[arg-type]


async def test_a_crash_before_the_commit_leaves_nothing_of_it(folder: Path) -> None:
    async with opened(str(folder), never) as store:
        await store.run(HOME, add("before"))

        def killed(rows: Rows) -> None:
            # More than the page cache, so that the file itself is already changed.
            for number in range(40):
                rows.insert(
                    "operations", id=str(number), request="r", outcome="done", result="x" * 200_000
                )
            crash(folder, "killed")

        await store.run(HOME, killed)
        left = folder.with_name("killed")
        assert (left / f"{FILE}-journal").stat().st_size and (left / FILE).stat().st_size > 10**6
        crash(folder, "committed")
    async with opened(str(left), never) as store:
        assert await store.run(HOME, ids) == ["before"]
    async with opened(str(folder.with_name("committed")), never) as store:
        assert len(await store.run(HOME, ids)) == 41


async def test_a_failed_work_is_rolled_back_and_tells_no_text(folder: Path) -> None:
    lost: list[str] = []
    async with opened(str(folder), lost.append) as store:

        def twice(rows: Rows) -> None:
            add("secret")(rows)
            add("secret")(rows)

        with pytest.raises(StorageError) as raised:
            await store.run(HOME, twice)
        assert raised.value.args == ("SQLITE_CONSTRAINT_PRIMARYKEY",)
        assert raised.value.__cause__ is None

        def fault(rows: Rows) -> None:
            add("secret")(rows)
            raise ValueError("secret")

        store.post(HOME, twice)
        store.post(HOME, fault)
        with pytest.raises(ValueError):
            await store.run(HOME, fault)
        assert await store.run(HOME, ids) == []
    assert lost == ["SQLITE_CONSTRAINT_PRIMARYKEY", "WORK"]


async def test_a_full_disk_costs_only_what_did_not_fit(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[sqlite3.Connection] = []

    def connect(*args: object, **options: object) -> sqlite3.Connection:
        made.append(sqlite3.connect(*args, **options))  # type: ignore[call-overload]
        return made[-1]

    monkeypatch.setattr(module, "connect", connect)
    lost: list[str] = []
    async with opened(str(folder), lost.append) as store:
        await store.run(HOME, add("before"))
        await store.run(HOME, lambda _: made[0].execute("PRAGMA max_page_count = 10"))
        with pytest.raises(StorageError, match="^SQLITE_FULL$"):
            await store.run(HOME, add("big", "x" * 100_000))
        store.post(HOME, add("big", "x" * 100_000))
        await store.run(HOME, add("small"))
        assert await store.run(HOME, ids) == ["before", "small"]
    assert lost == ["SQLITE_FULL"]


async def test_a_current_file_opens_without_a_write(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def connect(*args: object, **options: object) -> sqlite3.Connection:
        connection = sqlite3.connect(*args, **options)  # type: ignore[call-overload]
        connection.set_trace_callback(ran.append)
        return cast(sqlite3.Connection, connection)

    async with opened(str(folder), print) as store:
        await store.run(HOME, add("before"))
    monkeypatch.setattr(module, "connect", connect)
    async with opened(str(folder), print) as store:
        assert ran and not [sql for sql in ran if "user_version =" in sql or "CREATE" in sql]
        assert await store.run(HOME, ids) == ["before"]


async def test_the_loop_never_waits_and_the_end_waits_for_every_write(folder: Path) -> None:
    held, lost = threading.Event(), list[str]()
    async with opened(str(folder), lost.append) as store:
        store.post(HOME, lambda _: held.wait(10))
        for number in range(MAX_WAITING + 1):
            store.post(HOME, add(f"{number:03}"))
        waiting = asyncio.create_task(store.run(HOME, ids))
        for _ in range(100):
            await asyncio.sleep(0)
        assert not waiting.done() and lost == ["BUSY", "BUSY"]
        held.set()
        assert len(await waiting) == MAX_WAITING - 1
        store.post(HOME, add("last"))
    async with opened(str(folder), never) as store:
        assert (await store.run(HOME, ids))[-1] == "last"


async def test_a_cancel_at_the_end_still_closes(folder: Path) -> None:
    held, entered = threading.Event(), asyncio.Event()

    async def use() -> None:
        async with opened(str(folder), never) as store:
            store.post(HOME, lambda _: held.wait(10))
            store.post(HOME, add("kept"))
            entered.set()

    task = asyncio.create_task(use())
    await entered.wait()
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    held.set()
    async with asyncio.timeout(5):
        while True:
            try:
                async with opened(str(folder), never) as store:
                    assert await store.run(HOME, ids) == ["kept"]
                return
            except StorageError as error:
                assert error.reason == "IN_USE"
                await asyncio.sleep(0.01)


async def test_only_one_owner_of_a_private_folder(folder: Path, tmp_path: Path) -> None:
    async def refused(path: Path, reason: str) -> None:
        with pytest.raises(StorageError, match=f"^{reason}$"):
            async with opened(str(path), never):
                pass

    async with opened(str(folder), never):
        assert (folder / FILE).stat().st_mode & 0o777 == 0o600
        await refused(folder, "IN_USE")
    link = tmp_path / "link"
    link.symlink_to(folder)
    await refused(link, "FOLDER")
    await refused(tmp_path / "missing", "FOLDER")
    folder.chmod(0o750)
    await refused(folder, "FOLDER")
    folder.chmod(0o700)
    (folder / FILE).unlink()
    (folder / FILE).mkdir()
    await refused(folder, "FOLDER")
    (folder / FILE).rmdir()
    (folder / FILE).write_bytes(b"no database " * 100)
    await refused(folder, "SQLITE_NOTADB")


async def test_a_file_moves_on_from_each_version_and_never_back(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def reopen(*steps: str) -> None:
        monkeypatch.setattr(module, "MIGRATIONS", (*MIGRATIONS, *((step,) for step in steps)))
        async with opened(str(folder), never) as store:
            assert await store.run(HOME, ids) == ["kept"]

    async with opened(str(folder), never) as store:
        await store.run(HOME, add("kept"))
    first = "CREATE TABLE a (x TEXT) STRICT"
    await reopen(first)
    # The broken step leaves the file as it was, so the corrected one still runs.
    with pytest.raises(StorageError, match="^SQLITE_ERROR$"):
        await reopen(first, "CREATE TABLE b (x TEXT) STRICT", "nonsense")
    await reopen(first, "CREATE TABLE b (x TEXT) STRICT")
    with pytest.raises(StorageError, match="^SCHEMA$"):
        await reopen(first)


async def test_a_deleted_text_is_not_in_the_file(folder: Path) -> None:
    text = "a very private sentence"
    async with opened(str(folder), never) as store:
        await store.run(HOME, add("a", text))
        assert text.encode() in (folder / FILE).read_bytes()
        await store.run(HOME, lambda rows: rows.delete("operations"))
    assert [path.name for path in folder.iterdir()] == [FILE]
    assert text.encode() not in (folder / FILE).read_bytes()


# Operations


async def test_an_effect_starts_once_and_its_outcome_stays(folder: Path) -> None:
    async with opened(str(folder), never) as store:
        both = await asyncio.gather(*(begin(store, HOME, "a", "lamp on") for _ in range(2)))
        assert [(o.fresh, o.outcome) for o in both] == [
            (True, Outcome.UNCERTAIN),
            (False, Outcome.UNCERTAIN),
        ]
        await settle(store, HOME, "a", Outcome.DONE, "job 1")
        assert (await begin(store, HOME, "b", "lamp off")).fresh
        await settle(store, HOME, "b", Outcome.NOT_DONE)
    async with opened(str(folder), never) as store:
        known = await begin(store, HOME, "a", "lamp on")
        assert (known.fresh, known.outcome, known.result) == (False, Outcome.DONE, "job 1")
        failed = await begin(store, HOME, "b", "lamp off")
        assert (failed.fresh, failed.outcome) == (False, Outcome.NOT_DONE)
        with pytest.raises(ValueError):
            await begin(store, HOME, "a", "lamp off")
        await settle(store, HOME, "a", Outcome.DONE, "job 1")
        for outcome, result in (
            (Outcome.NOT_DONE, "job 1"),
            (Outcome.DONE, "job 2"),
            (Outcome.UNCERTAIN, ""),
        ):
            with pytest.raises(ValueError):
                await settle(store, HOME, "a", outcome, result)
        with pytest.raises(ValueError):
            await settle(store, HOME, "never begun", Outcome.DONE)


async def test_a_crash_during_an_effect_needs_a_readback(folder: Path) -> None:
    """Killed before the commit of begin() nothing began. Killed after it, nobody repeats it."""
    async with opened(str(folder), never) as store:
        await store.run(HOME, ids)
        crash(folder, "before")
        assert (await begin(store, HOME, "a", "lamp on")).fresh
        crash(folder, "after")
    async with opened(str(folder.with_name("before")), never) as store:
        assert (await begin(store, HOME, "a", "lamp on")).fresh
    async with opened(str(folder.with_name("after")), never) as store:
        for _ in range(2):
            again = await begin(store, HOME, "a", "lamp on")
            assert (again.fresh, again.outcome) == (False, Outcome.UNCERTAIN)
        await settle(store, HOME, "a", Outcome.DONE)
        assert (await begin(store, HOME, "a", "lamp on")).outcome is Outcome.DONE


async def test_the_same_id_in_two_households_is_two_operations(folder: Path) -> None:
    async with opened(str(folder), never) as store:
        assert (await begin(store, HOME, "a", "lamp on")).fresh
        await settle(store, HOME, "a", Outcome.DONE, "secret")
        for place in (OTHER, SIBLING):
            theirs = await begin(store, place, "a", "another")
            assert theirs.fresh and theirs.result == ""
