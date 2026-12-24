"""The pages with what the family said and what Mikrobi remembers of it (SV-030).

A deletion comes twice. The first POST shows what will be gone and changes nothing. The second one
has the digest of that in `confirmed`, and if something else would go by then, it is shown again.
Context of SV-060 does the rest, so the notes, the running conversation and a later reconnect lose
the text too. A correction changes one fact or one note and nothing that was said.

Each function gets a View, which is made for one request and has the robots of one household only,
and the fields of the request. A robot, a day or a number that is not of that household is Missing.
status.py decides who gets here.
"""

from asyncio import to_thread
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from hashlib import sha256
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from addon.supervisor.page import Html, hidden, joined, tag
from addon.v1.house import ZONE
from addon.v1.listener import Listener
from mikrobi.memory.context.family import Context, Note
from mikrobi.memory.context.statements import folded
from mikrobi.memory.history.memory import Memory, SpokenTurn
from mikrobi.storage.store import Place

FOUND = 50  # Turns that a search shows.
CHANGED = "Közben változott, ami törlődne. Nézd meg még egyszer."
DONE = {"deleted": "Törölve.", "changed": "Kijavítva."}
type Fields = Mapping[str, str]
type Deletion = Callable[[], Coroutine[Any, Any, object]]


class Missing(Exception):
    """The household has no such thing, or not any more."""


@dataclass(frozen=True, slots=True)
class View:
    listener: Listener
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
    return None if context is None else View(listener, context, listener.shared.memories, token)


def named(places: tuple[Place, ...]) -> dict[Place, str]:
    if len(places) == 1:
        return {places[0]: "Mikrobi"}
    return {place: f"Mikrobi {number}" for number, place in enumerate(places, 1)}


def clock(at_ms: int, form: str = "%H:%M") -> str:
    return datetime.fromtimestamp(at_ms / 1_000, ZoneInfo(ZONE)).strftime(form)


def _done(fields: Fields) -> list[Html]:
    told = DONE.get(fields.get("done", ""))
    return [tag("p", told, class_="notice")] if told else []


def _delete(view: View, title: str, **what: str) -> Html:
    return tag(
        "form",
        hidden(token=view.token, **what),
        tag("button", title, class_="danger"),
        method="post",
        action="delete",
    )


def _turn(view: View, place: Place, day: str, turn: SpokenTurn, where: str = "") -> Html:
    return tag(
        "article",
        tag("small", f"{where} {clock(turn.at_ms)}"),
        tag("p", tag("b", "Kérdés: "), turn.question),
        tag("p", tag("b", "Mikrobi: "), turn.answer or "(nem hallatszott)"),
        _delete(view, "Törlés…", what="turn", robot=place.device, day=day, id=turn.id),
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
        ends = [
            _delete(view, "Az egész nap törlése…", what="day", robot=place.device, day=day),
            _delete(view, "Minden törlése…", what="all"),
        ]
        return joined(
            *_done(fields),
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
            *(_turn(view, place, day, turn) for turn in turns),
            *(ends if day else ends[1:]),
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

    found: list[tuple[int, Place, str, SpokenTurn]] = []
    for place in view.context.places if words else ():
        memory, count = view.memories[place], 0
        for day in reversed(await memory.days()):
            turns = await memory.read(day, says)
            found += [(turn.at_ms, place, day, turn) for turn in turns]
            if (count := count + len(turns)) > FOUND:
                break
    found.sort(key=lambda hit: hit[0], reverse=True)
    told = f"{len(found)} találat" if len(found) <= FOUND else f"A legújabb {FOUND} találat"
    hits = (
        _turn(view, place, day, turn, f"{view.names[place]}, {day}")
        for _, place, day, turn in found[:FOUND]
    )
    return joined(_searching(view, asked), tag("h2", told), *hits)


def _item(view: View, where: str, text: str, **what: str) -> Html:
    """A fact or a note, with its correction. Both buttons send the same form."""
    return tag(
        "article",
        tag(
            "form",
            hidden(token=view.token, **what),
            tag("label", tag("small", where), tag("input", type="text", name="text", value=text)),
            tag(
                "p",
                tag("button", "Javítás"),
                tag("button", "Törlés…", class_="danger", formaction="delete"),
                class_="row",
            ),
            method="post",
            action="change",
        ),
    )


async def memory(view: View, fields: Fields) -> Html:
    facts = view.context.facts
    notes: list[tuple[Place, Note]] = []
    for place in view.context.places:
        notes += [(place, note) for note in await view.context.notes(place)]
    notes.sort(key=lambda row: row[1].day, reverse=True)

    def shown() -> Html:
        told = [_item(view, fact.day, fact.text, what="fact", n=str(fact.n)) for fact in facts]
        written = [
            _item(
                view,
                f"{note.day}, {view.names[place]}",
                note.text,
                what="note",
                robot=place.device,
                n=str(note.n),
            )
            for place, note in notes
        ]
        return joined(
            *_done(fields),
            tag("p", tag("small", "A javítás a korábbi beszélgetéseket nem írja át.")),
            tag("h2", "Amit a család kért megjegyezni"),
            *(told or [tag("p", "Még semmit.")]),
            tag("h2", "Rövid emlékek a napokról"),
            tag("p", tag("small", "Ezeket a modell írta a beszélgetésekből, tévedhet.")),
            *(written or [tag("p", "Még egy sincs.")]),
        )

    return await to_thread(shown)


def _number(fields: Fields) -> int:
    text = fields.get("n", "")
    if not (text.isascii() and text.isdigit() and len(text) < 16):
        raise Missing
    return int(text)


async def change(view: View, fields: Fields) -> str:
    """Rejected if the text is empty, too long or too much."""
    number, text = _number(fields), fields.get("text", "")
    match fields.get("what"):
        case "fact":
            found = await view.context.change(number, text)
        case "note":
            found = await view.context.change_note(view.place(fields), number, text)
        case _:
            raise Missing
    if not found:
        raise Missing
    return "memory?done=changed"


async def delete(view: View, fields: Fields) -> Html | str:
    told, exactly, back, work = await _deletion(view, fields)
    seen = sha256(repr((told, exactly)).encode()).hexdigest()
    confirmed = fields.get("confirmed")
    if confirmed == seen:
        await work()
        return f"{back}{'&' if '?' in back else '?'}done=deleted"
    kept = {name: fields[name] for name in ("what", "robot", "day", "id", "n") if name in fields}
    return joined(
        tag("h2", "Biztosan törlöd?"),
        *([tag("p", CHANGED, class_="notice")] if confirmed else []),
        *(tag("p", line) for line in told),
        tag("p", "Ezt nem lehet visszavonni."),
        _delete(view, "Igen, végleg törlöm", confirmed=seen, **kept),
        tag("p", tag("a", "Mégsem", href=back)),
    )


async def _deletion(view: View, fields: Fields) -> tuple[list[str], object, str, Deletion]:
    """What will be gone in words and exactly, the page to go on with, and the work.

    Missing if there is no such thing.
    """
    context, day = view.context, fields.get("day", "")
    match fields.get("what"):
        case "all":
            ids: list[str] = []
            for memory in (view.memories[place] for place in context.places):
                for day in await memory.days():
                    ids += [turn.id for turn in await memory.read(day)]
            told = [
                f"Minden beszélgetés ({len(ids)} forduló), minden rövid emlék és mind a "
                f"{len(context.facts)} megjegyzett dolog, a család összes robotjánál."
            ]
            exactly = ids, [fact.n for fact in context.facts]
            return told, exactly, "conversations", context.delete_everything
        case "fact":
            number = _number(fields)
            facts = [fact.text for fact in context.facts if fact.n == number]
            if not facts:
                raise Missing
            reach = await context.reach(facts[0])
            told = [
                f"„{facts[0]}”",
                f"Vele törlődik minden, ami ugyanezt mondja: {reach.turns} forduló és "
                f"{reach.notes} rövid emlék.",
            ]
            # Once more, because it may have been corrected during the count.
            now = [fact.text for fact in context.facts if fact.n == number]
            return told, (now, reach), "memory", partial(context.delete_fact, number)
    place = view.place(fields)
    notes = await context.notes(place)
    if fields.get("what") == "note":
        number = _number(fields)
        texts = [note.text for note in notes if note.n == number]
        if not texts:
            raise Missing
        return [f"„{texts[0]}”"], number, "memory", partial(context.delete_note, place, number)
    turns = await view.memories[place].read(day)
    work: Deletion
    match fields.get("what"):
        case "turn":
            id = fields.get("id", "")
            turns = [turn for turn in turns if turn.id == id]
            told = [f"„{turn.question}”" for turn in turns]
            work = partial(context.delete_turn, place, day, id)
        case "day":
            told = [f"{view.names[place]}, {day}: {len(turns)} forduló."]
            work = partial(context.delete_day, place, day)
        case _:
            raise Missing
    if not turns:
        raise Missing
    beside = f"A nap rövid emlékei is törlődnek: {sum(note.day == day for note in notes)}."
    back = f"conversations?{urlencode({'robot': place.device, 'day': day})}"
    return [*told, beside], [turn.id for turn in turns], back, work
