"""Two invented households with one folder over several starts, on a simulated calendar."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from mikrobi.memory.context.family import Context, known
from mikrobi.memory.history.memory import Memory, remembered
from mikrobi.storage.store import Place, Store, opened

ONE, TWO, OTHER = Place("h1", "d1"), Place("h1", "d2"), Place("h2", "d1")
ZONE = ZoneInfo("Europe/Budapest")
DAY = "2030-03-01"


class Home:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.now = datetime(2030, 3, 1, 12, tzinfo=UTC)
        self.lost: list[str] = []
        folder.mkdir(mode=0o700)

    def later(self, days: int) -> None:
        self.now += timedelta(days=days)

    @asynccontextmanager
    async def start(self) -> AsyncIterator["Started"]:
        async with opened(str(self.folder), self.lost.append) as store:
            memories = {
                place: await remembered(
                    store, place, ZONE, lambda: int(self.now.timestamp() * 1_000)
                )
                for place in (ONE, TWO, OTHER)
            }
            mine = {place: memories[place] for place in (ONE, TWO)}
            yield Started(
                store,
                memories,
                await known(store, "h1", mine),
                await known(store, "h2", {OTHER: memories[OTHER]}),
            )


class Started:
    def __init__(
        self, store: Store, memories: dict[Place, Memory], ours: Context, others: Context
    ) -> None:
        self.store, self.memories, self.ours, self.others = store, memories, ours, others

    def say(self, id: str, question: str, answer: str = "Értem.", place: Place = ONE) -> None:
        self.memories[place].begin(id, question)
        self.memories[place].heard(id, answer)

    async def turns(self, place: Place = ONE) -> list[str]:
        memory = self.memories[place]
        return [turn.id for day in await memory.days() for turn in await memory.read(day)]

    async def notes(self, place: Place = ONE) -> list[tuple[str, str]]:
        context = self.ours if place.household == "h1" else self.others
        return [(note.day, note.text) for note in await context.notes(place)]


class Model:
    """Writes `lines` for any day, or one note for each question that it was shown."""

    def __init__(self, *lines: str) -> None:
        self.lines = lines
        self.asked: list[tuple[Place, str]] = []
        self.before: Callable[[], object] = lambda: None

    async def __call__(self, place: Place, rules: str, text: str) -> str:
        self.asked.append((place, text))
        self.before()
        told = [line.removeprefix("Család: ") for line in text.splitlines() if "Család: " in line]
        return "\n".join(f"- {line}" for line in self.lines or told)
