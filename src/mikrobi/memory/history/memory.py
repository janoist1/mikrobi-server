"""The spoken turns of one place. The package contract states the rules."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from json import dumps, loads
from zlib import compress, decompress

from mikrobi.identity.principals import Redacted
from mikrobi.storage.store import Place, Rows, Store

RECENT = 12
REACH = 500  # So many turns of the last days are looked at for the kept ones at a start.
KEEP_DAYS = 3
COLUMNS = "id, at_ms, question, answer, beside"


@dataclass(frozen=True, slots=True, repr=False)
class SpokenTurn(Redacted):
    id: str
    at_ms: int
    question: str
    answer: str
    beside: int = 0
    """So many characters at the end of `answer` tell of a device (SV-032)."""

    @property
    def own(self) -> str:
        return self.answer[: len(self.answer) - self.beside].rstrip()


GAP = SpokenTurn("", 0, "", "")  # Stands for forgotten turns, so that no others seem adjacent.

type Kept = Callable[[Sequence[tuple[str, str]]], Sequence[int]]
"""Which of these exchanges, as own() tells them, stay in reach when they are not recent."""


async def remembered(
    store: Store,
    place: Place,
    zone: tzinfo,
    utc_ms: Callable[[], int],
    kept: Kept = lambda exchanges: (),
) -> "Memory":
    memory = Memory(store, place, zone, utc_ms, kept)
    await memory.load()
    return memory


class Memory:
    def __init__(
        self, store: Store, place: Place, zone: tzinfo, utc_ms: Callable[[], int], kept: Kept
    ) -> None:
        self._store = store
        self._place = place
        self._zone = zone
        self._utc_ms = utc_ms
        self._today = ""
        self._kept = kept
        self._older: list[SpokenTurn] = []
        """What is kept of the turns before `_recent`."""
        self._recent: dict[str, SpokenTurn] = {}

    async def load(self) -> None:
        """Pre: before the first turn."""
        self._today, limit = self._days(self._utc_ms())

        def work(rows: Rows) -> tuple[list[SpokenTurn], list[SpokenTurn]]:
            latest = rows.select(
                "turns",
                COLUMNS,
                "answer != '' AND day >= ?",
                limit,
                tail=f"ORDER BY n DESC LIMIT {REACH}",
            )
            return self._split([_turn(*row) for row in reversed(latest)])

        self._older, recent = await self._store.run(self._place, work)
        self._recent = {turn.id: turn for turn in recent}
        self._store.post(self._place, lambda rows: _archive(rows, limit))

    def _split(self, turns: list[SpokenTurn]) -> tuple[list[SpokenTurn], list[SpokenTurn]]:
        """What is kept of the older turns, and the recent ones."""
        keep = set(self._kept([(turn.question, turn.own) for turn in turns]))
        older: list[SpokenTurn] = []
        for at, turn in enumerate(turns[:-RECENT]):
            if at in keep:
                older.append(turn)
            elif older and older[-1] is not GAP:
                older.append(GAP)
        # The beginning tells what it is. In the middle something may be missing.
        return [*older[:1], *older[1:][-RECENT:]], turns[-RECENT:]

    def begin(self, id: str, question: str) -> None:
        now = self._utc_ms()
        day, limit = self._days(now)
        heard = [turn for turn in self._recent.values() if turn.answer]
        # The new one counts only once it is heard, so it pushes nothing out yet.
        if len(heard) > RECENT:
            self._older, heard = self._split([*self._older, *heard])
        turns = [*heard, SpokenTurn(id, now, question, "")]
        self._recent = {turn.id: turn for turn in turns}
        self._store.post(
            self._place,
            lambda rows: rows.insert(
                "turns", id=id, day=day, at_ms=now, question=question, answer=""
            ),
        )
        if day != self._today:
            self._today = day
            self._store.post(self._place, lambda rows: _archive(rows, limit))

    def heard(self, id: str, answer: str, beside: int = 0) -> bool:
        """Pre: begun. Only the latest turn can still change. False if it was deleted."""
        turn = self._recent.get(id)
        if turn is None:
            return False
        if (turn.answer, turn.beside) == (answer, beside):
            return True
        self._recent[id] = SpokenTurn(id, turn.at_ms, turn.question, answer, beside)
        self._store.post(
            self._place,
            lambda rows: rows.update("turns", {"answer": answer, "beside": beside}, "id = ?", id),
        )
        return True

    def recent(self) -> tuple[tuple[str, str], ...]:
        """Question and answer, oldest first. Before the latest RECENT ones only what is kept."""
        return tuple((turn.question, turn.answer) for turn in self._reach())

    def own(self) -> tuple[tuple[str, str], ...]:
        """recent(), but without what tells of a device. So an answer may be empty."""
        return tuple((turn.question, turn.own) for turn in self._reach())

    def _reach(self) -> list[SpokenTurn]:
        heard = [turn for turn in self._recent.values() if turn.answer]
        if len(heard) > RECENT:
            older, heard = self._split([*self._older, *heard])
        else:
            older = self._older
        return [*older, *heard]

    def today(self) -> str:
        return self._days(self._utc_ms())[0]

    async def days(self) -> list[str]:
        return await self._store.run(self._place, stored_days)

    async def read(
        self, day: str, wanted: Callable[[SpokenTurn], bool] = lambda turn: True
    ) -> list[SpokenTurn]:
        """`wanted` runs on the thread of the store."""

        def work(rows: Rows) -> list[SpokenTurn]:
            return [turn for turn in read_day(rows, day) if wanted(turn)]

        return await self._store.run(self._place, work)

    async def delete_turn(self, day: str, id: str) -> bool:
        """False if that day has no such turn."""
        self.forget(lambda turn: turn.id == id)

        def work(rows: Rows) -> bool:
            return _keep(rows, day, lambda turn: turn.id != id)

        return await self._store.run(self._place, work)

    async def saying(self, says: Callable[[SpokenTurn], bool]) -> list[str]:
        """The day of each such turn, oldest first. `says` runs on the thread of the store."""

        found: list[str] = []
        for day in await self.days():  # One by one, so that others get at the store in between.
            found += [day for _ in await self.read(day, says)]
        return found

    async def delete_saying(self, says: Callable[[SpokenTurn], bool]) -> bool:
        """False if there is no such turn. `says` runs on the thread of the store too."""

        def work(rows: Rows) -> bool:
            return any([_keep(rows, day, lambda turn: not says(turn)) for day in stored_days(rows)])

        self.forget(says)
        return await self._store.run(self._place, work)

    async def delete_day(self, day: str) -> None:
        self.forget(lambda turn: self._days(turn.at_ms)[0] == day)
        await self._delete("day = ?", day)

    async def delete_all(self) -> None:
        self.forget(lambda turn: True)
        await self._delete("1")

    def forget(self, deleted: Callable[[SpokenTurn], bool]) -> None:
        """Only here and at once. Each deletion begins with it, before it waits for the store."""
        self._older = [GAP if deleted(turn) else turn for turn in self._older]
        self._recent = {id: turn for id, turn in self._recent.items() if not deleted(turn)}

    async def _delete(self, where: str, *values: str) -> None:
        def work(rows: Rows) -> None:
            for table in ("turns", "days", "notes", "digests"):
                rows.delete(table, where, *values)

        await self._store.run(self._place, work)

    def _days(self, at_ms: int) -> tuple[str, str]:
        """The local day, and the first one that is not compressed then."""
        day = datetime.fromtimestamp(at_ms / 1_000, self._zone).date()
        return day.isoformat(), (day - timedelta(days=KEEP_DAYS)).isoformat()


# Inside a transaction


def _turn(
    id: object, at_ms: object, question: object, answer: object, beside: object = 0
) -> SpokenTurn:
    assert isinstance(at_ms, int) and isinstance(beside, int)
    return SpokenTurn(str(id), at_ms, str(question), str(answer), beside)


def _archived(rows: Rows, day: str) -> list[SpokenTurn]:
    turns: list[SpokenTurn] = []
    for (packed,) in rows.select("days", "turns", "day = ?", day):
        assert isinstance(packed, bytes)
        turns += [_turn(*row) for row in loads(decompress(packed))]
    return turns


def stored_days(rows: Rows) -> list[str]:
    return sorted({str(day) for table in ("turns", "days") for (day,) in rows.select(table, "day")})


def _keep(rows: Rows, day: str, kept: Callable[[SpokenTurn], bool]) -> bool:
    """Delete the other turns, and the notes that were made of that day. False if all are kept.

    Without its row in `digests` the day is as one that never had notes.
    """
    archived, plain = _archived(rows, day), _plain(rows, day)
    gone = [turn.id for turn in plain if not kept(turn)]
    left = [turn for turn in archived if kept(turn)]
    if not gone and len(left) == len(archived):
        return False
    for id in gone:
        rows.delete("turns", "id = ?", id)
    if len(left) < len(archived):
        _put(rows, day, left)
    for table in ("notes", "digests"):
        rows.delete(table, "day = ?", day)
    return True


def _plain(rows: Rows, day: str) -> list[SpokenTurn]:
    found = rows.select("turns", COLUMNS, "day = ?", day, tail="ORDER BY n")
    return [_turn(*row) for row in found]


def read_day(rows: Rows, day: str) -> list[SpokenTurn]:
    """An archived day has later turns too if the clock was set back."""
    return _archived(rows, day) + _plain(rows, day)


def _put(rows: Rows, day: str, turns: list[SpokenTurn]) -> None:
    rows.delete("days", "day = ?", day)
    if turns:
        table = [[t.id, t.at_ms, t.question, t.answer, t.beside] for t in turns]
        rows.insert("days", day=day, turns=compress(dumps(table, ensure_ascii=False).encode()))


def _archive(rows: Rows, limit: str) -> None:
    for (found,) in rows.select("turns", "DISTINCT day", "day < ?", limit):
        day = str(found)
        _put(rows, day, read_day(rows, day))
        rows.delete("turns", "day = ?", day)
