"""The pages with what the family said and what Mikrobi remembers of it (SV-030).

Each function gets a View, which is made for one request and has the robots of one household only,
and the fields of the request. A robot, a day or a number that is not of that household is Missing.
status.py decides who gets here.
"""

from asyncio import to_thread
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from addon.supervisor.page import Html, hidden, joined, tag
from addon.v1.house import ZONE
from addon.v1.listener import Listener
from mikrobi.memory.context.family import Context, Note
from mikrobi.memory.context.statements import folded
from mikrobi.memory.history.memory import Memory, SpokenTurn
from mikrobi.storage.store import Place

FOUND = 50  # Turns that a search shows.
type Fields = Mapping[str, str]


class Missing(Exception):
    """The household has no such thing, or not any more."""


@dataclass(frozen=True, slots=True)
class View:
    context: Context
    memories: Mapping[Place, Memory]
    token: str
    """Proves that a POST comes from a page of ours."""

    @property
    def names(self) -> dict[Place, str]:
        return named(self.context.places)

    def place(self, fields: Fields) -> Place:
        """The first robot if none is named."""
        asked = fields.get("robot")
        for place in self.context.places:
            if asked in (None, place.device):
                return place
        raise Missing


def view(listener: Listener, household: str, token: str) -> View | None:
    context = listener.shared.families.of(household)
    return None if context is None else View(context, listener.shared.memories, token)


def named(places: tuple[Place, ...]) -> dict[Place, str]:
    if len(places) == 1:
        return {places[0]: "Mikrobi"}
    return {place: f"Mikrobi {number}" for number, place in enumerate(places, 1)}


def clock(at_ms: int, form: str = "%H:%M") -> str:
    return datetime.fromtimestamp(at_ms / 1_000, ZoneInfo(ZONE)).strftime(form)


def _turn(turn: SpokenTurn, day: str = "") -> Html:
    return tag(
        "article",
        tag("small", f"{day} {clock(turn.at_ms)}"),
        tag("p", tag("b", "Kérdés: "), turn.question),
        tag("p", tag("b", "Mikrobi: "), turn.answer or "(nem hallatszott)"),
    )


async def conversations(view: View, fields: Fields) -> Html:
    """One day of one robot, the latest unless another one is asked for."""
    place = view.place(fields)
    days = (await view.memories[place].days())[::-1]
    day = fields.get("day", "")
    if day not in days:
        day = days[0] if days else ""
    turns = await view.memories[place].read(day)

    def shown() -> Html:
        robots = [
            tag("option", name, value=robot.device, selected=robot == place)
            for robot, name in view.names.items()
        ]
        choice = tag("label", "Robot ", tag("select", *robots, name="robot"))
        dates = [tag("option", date, value=date, selected=date == day) for date in days]
        return joined(
            tag(
                "form",
                *([choice] if len(robots) > 1 else []),
                tag("label", "Nap ", tag("select", *dates, name="day")),
                tag("button", "Mutasd"),
                action="conversations",
                class_="row",
            ),
            _searching(view, ""),
            tag("h2", f"{view.names[place]}, {day}") if day else tag("p", "Még nincs beszélgetés."),
            *(_turn(turn) for turn in turns),
        )

    return await to_thread(shown)  # A long day would hold up the voices of the robots.


def _searching(view: View, words: str) -> Html:
    """A POST, so that the words are in no address and in no log on the way."""
    return tag(
        "form",
        hidden(token=view.token),
        tag(
            "label", "Keresés minden napban", tag("input", type="search", name="words", value=words)
        ),
        tag("button", "Keresés"),
        method="post",
        action="conversations",
    )


async def search(view: View, fields: Fields) -> Html:
    """The latest turns with these words side by side, whatever their accents."""
    words = " ".join(folded(asked := fields.get("words", "")))

    def says(turn: SpokenTurn) -> bool:
        return any(words in " ".join(folded(text)) for text in (turn.question, turn.answer))

    found: list[tuple[int, str, SpokenTurn]] = []
    for place, name in view.names.items() if words else ():
        memory, count = view.memories[place], 0
        for day in reversed(await memory.days()):
            turns = await memory.read(day, says)
            found += [(turn.at_ms, f"{name}, {day}", turn) for turn in turns]
            if (count := count + len(turns)) > FOUND:
                break
    found.sort(key=lambda hit: hit[0], reverse=True)
    told = f"{len(found)} találat" if len(found) <= FOUND else f"A legújabb {FOUND} találat"
    hits = (_turn(turn, where) for _, where, turn in found[:FOUND])
    return joined(_searching(view, asked), tag("h2", told), *hits)


async def memory(view: View, fields: Fields) -> Html:
    facts = [
        tag("article", tag("small", fact.day), tag("p", fact.text)) for fact in view.context.facts
    ]
    parts = [
        tag("h2", "Amit a család kért megjegyezni"),
        *(facts or [tag("p", "Még semmit.")]),
        tag("h2", "Rövid emlékek a napokról"),
        tag("p", tag("small", "Ezeket a modell írta a beszélgetésekből, tévedhet.")),
    ]
    notes: list[tuple[str, str, Note]] = []
    for place, name in view.names.items():
        notes += [(note.day, name, note) for note in await view.context.notes(place)]
    notes.sort(key=lambda row: row[0], reverse=True)
    parts += [
        tag("article", tag("small", f"{day}, {name}"), tag("p", note.text))
        for day, name, note in notes
    ]
    return joined(*parts, *([] if notes else [tag("p", "Még egy sincs.")]))
