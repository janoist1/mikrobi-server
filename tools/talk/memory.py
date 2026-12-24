"""What the robot of home.sh remembers of its family, for the owner's eyes and hands (SV-060).

    python -m tools.talk.memory <private folder> list
    python -m tools.talk.memory <private folder> add "Zoé szereti a dínókat"
    python -m tools.talk.memory <private folder> change <fact> "Zoé a sárkányokat szereti"
    python -m tools.talk.memory <private folder> day <YYYY-MM-DD> [again]
    python -m tools.talk.memory <private folder> delete fact|note <number>
    python -m tools.talk.memory <private folder> delete turn <YYYY-MM-DD> <number>
    python -m tools.talk.memory <private folder> delete day <YYYY-MM-DD>
    python -m tools.talk.memory <private folder> delete all

It works on memory/ of the live providers and never on memory-doubles/. A running server holds the
file, so this refuses until that is stopped. It asks no provider: `day ... again` only marks
the day, and the next live run makes its notes when nobody talks.

The text goes to a terminal and nowhere else, so a pipe or a file is refused.
mikrobi.memory.context tells what a delete takes with it.
"""

import asyncio
import sys
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from addon.v1.house import ZONE, House
from addon.v1.listener import utc_ms
from mikrobi.memory.asked.asked import recorded
from mikrobi.memory.context.family import Context, Rejected, known
from mikrobi.memory.history.memory import Memory, remembered
from mikrobi.storage.store import Place, StorageError, opened
from tools.talk import folder
from tools.talk.talk import Stop

USAGE = """Usage, in the repository: .venv/bin/python -m tools.talk.memory <private folder> <command>
  list                          what the family asked to remember, the days and their notes
  add "<sentence>"              a new fact
  change <number> "<sentence>"  correct a fact
  day <YYYY-MM-DD>              the conversations and notes of a day
  day <YYYY-MM-DD> again        the next live run makes the notes of the day again
  delete fact <number>          a fact, and every turn and note that says the same
  delete note <number>          a note
  delete turn <YYYY-MM-DD> <number>   a turn, and the notes of its day
  delete day <YYYY-MM-DD>       a whole day with its notes
  delete all                    everything, also the facts and the riddles that were asked

Before a delete it says how many turns and notes will go, and asks. A running server holds the file,
so stop that first (Ctrl-C). After a delete the next live run makes the notes of the day again from
the turns that are left."""
REJECTED = {
    "EMPTY": "There is no text to remember in this.",
    "LONG": "This is too long. Write it shorter.",
    "FULL": "The memory is full. Delete something first.",
}
STORAGE = {
    "IN_USE": "The server is running and holds the file. Stop it, then try again.",
    "FOLDER": "The folder memory is not yours alone, or not a folder. Run: chmod 700",
    "SCHEMA": "A newer version wrote the file, and this program does not know it.",
}


def on_terminal() -> bool:
    return sys.stdout.isatty()


def show(text: str) -> None:
    """Whatever was recognized, it cannot steer the terminal."""
    print("".join(c if c.isprintable() else " " for c in text))


class Desk:
    def __init__(self, context: Context, memory: Memory, place: Place) -> None:
        self._context = context
        self._memory = memory
        self._place = place

    async def run(self, words: list[str]) -> None:
        match words:
            case ["list"]:
                await self._list()
            case ["add", text]:
                new, _ = await self._context.add(text)
                print("Remembered." if new else "This is there already.")
            case ["change", number, text]:
                _require(await self._context.change(_number(number), text))
                print("Changed.")
            case ["day", day]:
                await self._day(_date(day))
            case ["day", day, "again"]:
                if not await self._context.again(self._place, _date(day)):
                    raise Stop("This day is not over, or there is nothing about it.")
                print("The next live run makes the notes of this day, when nobody talks.")
            case ["delete", *what]:
                await self._delete(what)
            case _:
                raise Stop(USAGE)

    async def _list(self) -> None:
        print("What the family asked to remember:")
        for fact in self._context.facts:
            show(f"  {fact.n}. {fact.text} ({fact.day})")
        if not self._context.facts:
            print("  (nothing)")
        notes = await self._context.notes(self._place)
        print("Days:")
        days = await self._memory.days()
        for day in sorted({*days, *(note.day for note in notes)}):
            print(f"  {day}, turns: {len(await self._memory.read(day))}")
            for note in notes:
                if note.day == day:
                    show(f"    note {note.n}. {note.text}")
        if not days:
            print("  (nothing)")

    async def _day(self, day: str) -> None:
        turns = await self._memory.read(day)
        _require(turns)
        for number, turn in enumerate(turns, 1):
            show(f"{number}. Question: {turn.question}")
            show(f"   Answer: {turn.answer or '(not heard)'}")
        for note in await self._context.notes(self._place):
            if note.day == day:
                show(f"note {note.n}. {note.text}")

    async def _delete(self, what: list[str]) -> None:
        context, place = self._context, self._place
        notes = await context.notes(place)
        match what:
            case ["fact", number]:
                facts = [fact for fact in context.facts if fact.n == _number(number)]
                _require(facts)
                reach = await context.reach(facts[0].text)
                _confirm(reach.turns, reach.notes)
                await context.delete_fact(facts[0].n)
            case ["note", number]:
                _require([note for note in notes if note.n == _number(number)])
                _confirm(0, 1)
                await context.delete_note(place, _number(number))
            case ["turn", day, number]:
                turns = await self._memory.read(_date(day))
                chosen = turns[_number(number) - 1 :][:1]
                _require(chosen)
                _confirm(1, sum(note.day == day for note in notes))
                await context.delete_turn(place, day, chosen[0].id)
            case ["day", day]:
                turns = await self._memory.read(_date(day))
                _require(turns)
                _confirm(len(turns), sum(note.day == day for note in notes))
                await context.delete_day(place, day)
            case ["all"]:
                print("Everything will be deleted, also the facts and the riddles that were asked.")
                days = [await self._memory.read(day) for day in await self._memory.days()]
                _confirm(sum(map(len, days)), len(notes))
                await context.delete_everything()
            case _:
                raise Stop(USAGE)
        print("Deleted.")


def _require(found: object) -> None:
    if not found:
        raise Stop("There is no such thing.")


def _confirm(turns: int, notes: int) -> None:
    print(f"Deleted for good: turns: {turns}, notes: {notes}.")
    if input("If you are sure, type yes: ") != "yes":
        raise Stop("Nothing was deleted.")


def _number(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 0 < len(text) < 10 or int(text) == 0:
        raise Stop("The number has to be positive, as the list shows it.")
    return int(text)


def _date(text: str) -> str:
    try:
        if date.fromisoformat(text).isoformat() == text:
            return text
    except ValueError:
        pass
    raise Stop("Write the day like this: 2030-03-01")


async def work(data: Path, words: list[str]) -> None:
    """On the one robot of home_server.py."""
    (robot,) = House(1, 1).robots
    place = Place(robot.household, robot.name)
    async with opened(str(data), lambda _: None) as store:
        memory = await remembered(store, place, ZoneInfo(ZONE), utc_ms)
        asked = await recorded(store, place.household)
        context = await known(store, place.household, {place: memory}, asked)
        await Desk(context, memory, place).run(words)


def main(args: list[str]) -> int:
    if len(args) < 2 or args[0].startswith("-"):
        print(USAGE)
        return 0 if args in (["-h"], ["--help"]) else 2
    private, words = Path(args[0]), args[1:]
    try:
        if not on_terminal():
            raise Stop("The family's texts are shown only in a terminal, not in a file or a pipe.")
        if not private.is_dir():
            raise Stop("The private folder does not exist.")
        folder.require_unpublished(private)
        data = private / folder.MEMORY
        if words[0] == "add":
            data.mkdir(mode=0o700, exist_ok=True)
        elif not data.is_dir():
            raise Stop("The robot has not remembered anything yet.")
        asyncio.run(work(data, words))
        return 0
    except Rejected as error:
        print(REJECTED[error.reason])
    except StorageError as error:
        print(STORAGE.get(error.reason, f"The file cannot be used ({error.reason})."))
    except (Stop, folder.FolderError) as reason:
        print(reason)
    except (EOFError, KeyboardInterrupt):
        print("\nYou stopped it.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
