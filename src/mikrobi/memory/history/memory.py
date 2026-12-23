"""The spoken turns of one place. The package contract states the rules."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from json import dumps, loads
from zlib import compress, decompress

from mikrobi.identity.principals import Redacted
from mikrobi.storage.store import Place, Rows, Store

RECENT = 12
KEEP_DAYS = 3
COLUMNS = "id, at_ms, question, answer"


@dataclass(frozen=True, slots=True, repr=False)
class SpokenTurn(Redacted):
    id: str
    at_ms: int
    question: str
    answer: str


async def remembered(
    store: Store, place: Place, zone: tzinfo, utc_ms: Callable[[], int]
) -> "Memory":
    memory = Memory(store, place, zone, utc_ms)
    await memory.load()
    return memory


class Memory:
    def __init__(self, store: Store, place: Place, zone: tzinfo, utc_ms: Callable[[], int]) -> None:
        self._store = store
        self._place = place
        self._zone = zone
        self._utc_ms = utc_ms
        self._today = ""
        self._recent: dict[str, SpokenTurn] = {}

    async def load(self) -> None:
        """Pre: before the first turn."""
        self._today, limit = self._days(self._utc_ms())

        def work(rows: Rows) -> list[SpokenTurn]:
            latest = rows.select(
                "turns",
                COLUMNS,
                "answer != '' AND day >= ?",
                limit,
                tail=f"ORDER BY n DESC LIMIT {RECENT}",
            )
            return [_turn(*row) for row in reversed(latest)]

        self._recent = {turn.id: turn for turn in await self._store.run(self._place, work)}
        self._store.post(self._place, lambda rows: _archive(rows, limit))

    def begin(self, id: str, question: str) -> None:
        now = self._utc_ms()
        day, limit = self._days(now)
        heard = [turn for turn in self._recent.values() if turn.answer]
        # The new one counts only once it is heard, so it pushes nothing out yet.
        turns = [*heard[-RECENT:], SpokenTurn(id, now, question, "")]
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

    def heard(self, id: str, answer: str) -> None:
        """Pre: begun. Only the latest turn can still change, and none that was deleted."""
        turn = self._recent.get(id)
        if turn is None or turn.answer == answer:
            return
        self._recent[id] = SpokenTurn(id, turn.at_ms, turn.question, answer)
        self._store.post(
            self._place, lambda rows: rows.update("turns", {"answer": answer}, "id = ?", id)
        )

    def recent(self) -> tuple[tuple[str, str], ...]:
        """Question and answer, oldest first."""
        turns = self._recent.values()
        return tuple((turn.question, turn.answer) for turn in turns if turn.answer)[-RECENT:]

    async def days(self) -> list[str]:
        def work(rows: Rows) -> list[str]:
            return sorted(
                {str(day) for table in ("turns", "days") for (day,) in rows.select(table, "day")}
            )

        return await self._store.run(self._place, work)

    async def read(self, day: str) -> list[SpokenTurn]:
        return await self._store.run(self._place, lambda rows: _read(rows, day))

    async def delete_turn(self, day: str, id: str) -> bool:
        """False if that day has no such turn."""
        self._recent.pop(id, None)

        def work(rows: Rows) -> bool:
            if rows.delete("turns", "day = ? AND id = ?", day, id):
                return True
            archived = _archived(rows, day)
            kept = [turn for turn in archived if turn.id != id]
            if len(kept) == len(archived):
                return False
            _put(rows, day, kept)
            return True

        return await self._store.run(self._place, work)

    async def delete_day(self, day: str) -> None:
        for id, turn in tuple(self._recent.items()):
            if self._days(turn.at_ms)[0] == day:
                del self._recent[id]
        await self._delete("day = ?", day)

    async def delete_all(self) -> None:
        self._recent.clear()
        await self._delete("1")

    async def _delete(self, where: str, *values: str) -> None:
        def work(rows: Rows) -> None:
            for table in ("turns", "days"):
                rows.delete(table, where, *values)

        await self._store.run(self._place, work)

    def _days(self, at_ms: int) -> tuple[str, str]:
        """The local day, and the first one that is not compressed then."""
        day = datetime.fromtimestamp(at_ms / 1_000, self._zone).date()
        return day.isoformat(), (day - timedelta(days=KEEP_DAYS)).isoformat()


# Inside a transaction


def _turn(id: object, at_ms: object, question: object, answer: object) -> SpokenTurn:
    assert isinstance(at_ms, int)
    return SpokenTurn(str(id), at_ms, str(question), str(answer))


def _archived(rows: Rows, day: str) -> list[SpokenTurn]:
    turns: list[SpokenTurn] = []
    for (packed,) in rows.select("days", "turns", "day = ?", day):
        assert isinstance(packed, bytes)
        turns += [_turn(*row) for row in loads(decompress(packed))]
    return turns


def _read(rows: Rows, day: str) -> list[SpokenTurn]:
    """An archived day has later turns too if the clock was set back."""
    later = rows.select("turns", COLUMNS, "day = ?", day, tail="ORDER BY n")
    return _archived(rows, day) + [_turn(*row) for row in later]


def _put(rows: Rows, day: str, turns: list[SpokenTurn]) -> None:
    rows.delete("days", "day = ?", day)
    if turns:
        table = [[turn.id, turn.at_ms, turn.question, turn.answer] for turn in turns]
        rows.insert("days", day=day, turns=compress(dumps(table, ensure_ascii=False).encode()))


def _archive(rows: Rows, limit: str) -> None:
    for (found,) in rows.select("turns", "DISTINCT day", "day < ?", limit):
        day = str(found)
        _put(rows, day, _read(rows, day))
        rows.delete("turns", "day = ?", day)
