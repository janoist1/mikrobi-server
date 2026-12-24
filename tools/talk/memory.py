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

The text goes to a terminal and nowhere else, so a pipe or a file is refused. What the user reads is
Hungarian. mikrobi.memory.context tells what a delete takes with it.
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

USAGE = """Használat a repó mappájából: .venv/bin/python -m tools.talk.memory <privát mappa> <parancs>
  list                          amit a család kért megjegyezni, a napok és a rövid emlékek
  add "<mondat>"                új megjegyzendő
  change <szám> "<mondat>"      egy megjegyzendő javítása
  day <ÉÉÉÉ-HH-NN>              egy nap beszélgetései és emlékei
  day <ÉÉÉÉ-HH-NN> again        a nap emlékei készüljenek el újra a következő éles futáskor
  delete fact <szám>            egy megjegyzendő, és minden forduló és emlék, amelyik ugyanezt mondja
  delete note <szám>            egy rövid emlék
  delete turn <ÉÉÉÉ-HH-NN> <szám>   egy forduló, és a napjának emlékei
  delete day <ÉÉÉÉ-HH-NN>       egy egész nap az emlékeivel
  delete all                    minden, a megjegyzendők és a feltett találós kérdések is

Törlés előtt kiírja, hány fordulót és emléket érint, és rákérdez. A futó szerver magánál tartja a fájlt, ezért előbb állítsd le (Ctrl-C). Törlés után a nap emlékei a
megmaradt fordulókból készülnek el újra, a következő éles futáskor."""
REJECTED = {
    "EMPTY": "Ebben nincs megjegyezhető szöveg.",
    "LONG": "Ez túl hosszú, írd le rövidebben.",
    "FULL": "Ez már nem fér a robot fejébe. Előbb törölj valamit.",
}
STORAGE = {
    "IN_USE": "A szerver éppen fut, és magánál tartja a fájlt. Állítsd le, aztán próbáld újra.",
    "FOLDER": "A memory almappa nem csak a tiéd, vagy nem mappa. Ez kell neki: chmod 700",
    "SCHEMA": "A fájlt egy újabb változat írta, ez a program nem ismeri.",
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
                print("Megjegyeztem." if new else "Ez már megvan.")
            case ["change", number, text]:
                _require(await self._context.change(_number(number), text))
                print("Kijavítva.")
            case ["day", day]:
                await self._day(_date(day))
            case ["day", day, "again"]:
                if not await self._context.again(self._place, _date(day)):
                    raise Stop("Ez a nap még tart, vagy nincs róla semmi.")
                print("A nap emlékei a következő éles futáskor készülnek el, amikor csend van.")
            case ["delete", *what]:
                await self._delete(what)
            case _:
                raise Stop(USAGE)

    async def _list(self) -> None:
        print("Amit a család kért megjegyezni:")
        for fact in self._context.facts:
            show(f"  {fact.n}. {fact.text} ({fact.day})")
        if not self._context.facts:
            print("  (semmi)")
        notes = await self._context.notes(self._place)
        print("Napok:")
        days = await self._memory.days()
        for day in sorted({*days, *(note.day for note in notes)}):
            print(f"  {day}, forduló: {len(await self._memory.read(day))}")
            for note in notes:
                if note.day == day:
                    show(f"    emlék {note.n}. {note.text}")
        if not days:
            print("  (semmi)")

    async def _day(self, day: str) -> None:
        turns = await self._memory.read(day)
        _require(turns)
        for number, turn in enumerate(turns, 1):
            show(f"{number}. Kérdés: {turn.question}")
            show(f"   Válasz: {turn.answer or '(nem hallatszott)'}")
        for note in await self._context.notes(self._place):
            if note.day == day:
                show(f"emlék {note.n}. {note.text}")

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
                print("Minden törlődik, a megjegyzendők és a feltett találós kérdések is.")
                days = [await self._memory.read(day) for day in await self._memory.days()]
                _confirm(sum(map(len, days)), len(notes))
                await context.delete_everything()
            case _:
                raise Stop(USAGE)
        print("Törölve.")


def _require(found: object) -> None:
    if not found:
        raise Stop("Ilyen nincs.")


def _confirm(turns: int, notes: int) -> None:
    print(f"Végleg törlődik: {turns} forduló és {notes} rövid emlék.")
    if input("Ha biztos, írd be, hogy igen: ") != "igen":
        raise Stop("Nem törlődött semmi.")


def _number(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 0 < len(text) < 10 or int(text) == 0:
        raise Stop("A sorszám egy pozitív szám, ahogy a lista mutatja.")
    return int(text)


def _date(text: str) -> str:
    try:
        if date.fromisoformat(text).isoformat() == text:
            return text
    except ValueError:
        pass
    raise Stop("A napot így írd: 2030-03-01")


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
            raise Stop("A család szövegei csak terminálban jelennek meg, fájlba vagy csőbe nem.")
        if not private.is_dir():
            raise Stop("A privát mappa nincs meg.")
        folder.require_unpublished(private)
        data = private / folder.MEMORY
        if words[0] == "add":
            data.mkdir(mode=0o700, exist_ok=True)
        elif not data.is_dir():
            raise Stop("A robot még semmit nem jegyzett meg.")
        asyncio.run(work(data, words))
        return 0
    except Rejected as error:
        print(REJECTED[error.reason])
    except StorageError as error:
        print(STORAGE.get(error.reason, f"A fájl nem használható ({error.reason})."))
    except (Stop, folder.FolderError) as reason:
        print(reason)
    except (EOFError, KeyboardInterrupt):
        print("\nMegszakítottad.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
