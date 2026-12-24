"""The page on which the owner tunes how a robot listens (SV-033).

It shows what the robot says about itself at that moment, and never what was only asked for. After
a change the browser goes back to the page, which asks the robot again. The robot keeps a new value
until it restarts. Nothing of it is stored here either.

Two reads and a change of two seconds each are the longest wait.
"""

from urllib.parse import urlencode

from addon.supervisor.family import Fields, Missing, View, clock
from addon.supervisor.page import Html, hidden, joined, tag
from addon.v1.reads import Desk
from mikrobi.storage.store import Place
from mikrobi.tools.registry.methods import AUDIO_GET, AUDIO_SET
from mikrobi.tools.registry.types import Code
from mikrobi.tools.robot.hearing import Hearing, Knob

UNITS = {"percent": "%", "ms": " ms", "permille": " ezrelék"}
_PHRASE = (
    "Ennyire kell biztosnak lennie abban, hogy a nevét hallotta. Magasabb: ritkábban ébred fel "
    "tévedésből, de többször kell szólítani. Alacsonyabb: könnyebben felébred, de néha akkor is, "
    "ha senki sem szólt hozzá."
)
WORDS = {
    "speech_gain": (
        "A beszéd erősítése",
        "Ennyire erősíti fel a robot azt, amit a kérdésből elküld. Magasabb: a halk vagy távoli "
        "beszédet is jobban érti, de a zaj is erősebb, és a közeli, hangos beszéd torz lesz. "
        "Alacsonyabb: a hangos beszéd tiszta marad, de a halk elveszhet.",
    ),
    "hold": (
        "Szünet a saját hangja után",
        "Ennyi ideig nem figyel, miután elhallgatott. Magasabb: biztosabban nem hallja meg saját "
        "magát, de a gyors válasz eleje elveszhet. Alacsonyabb: hamarabb figyel, de a saját "
        "hangját is kérdésnek vagy szólításnak veheti.",
    ),
    "wake_gain": (
        "Erősítés az ébresztőszóhoz",
        "Csak arra hat, hogyan figyel a nevére. Magasabb: messzebbről is meghallhatja, de a túl "
        "erős hang torz, és azt rosszabbul ismeri fel. Alacsonyabb: csak közelről hallja meg.",
    ),
    "wake_a": ("Az első ébresztőszó küszöbe", _PHRASE),
    "wake_b": ("A második ébresztőszó küszöbe", _PHRASE),
}
DONE = {
    "saved": "Elmentve, a robot már így figyel.",
    "waits": "A robot éppen beszélget. A változás a mostani válasza után lép életbe.",
    "wrong": "Ez az érték nem jó, ezért semmi sem változott. A határok az értékek mellett vannak.",
    "stale": "Közben megváltozott valami, ezért ezt nem mentettem el. Itt vannak a mostani értékek.",
    "busy": "Az utóbbi negyedórában túl sok változás volt, ezért ezt most nem mentettem el. "
    "Próbáld újra néhány perc múlva. A robot újraindítása is visszahozza a gyári értékeket.",
    "gone": "Nem sikerült elérni a robotot, ezért semmi sem változott.",
    "unsure": "A robot nem erősítette meg a változást. Itt az látszik, amit most mond magáról.",
}
UNTIL = (
    "Amit itt elmentesz, a robot következő újraindításáig érvényes. Utána a gyári értékekkel indul."
)


def _desk(view: View, place: Place) -> Desk | str:
    """The robot, or why it cannot be tuned now."""
    connection = view.listener.connected(place)
    if connection is None or connection.desk is None:
        known = view.listener.shared.presence.get(place)
        if known is None:
            return "Ez a robot a szerver indulása óta nem jelentkezett. Kapcsold be."
        seen = f"Utoljára itt volt: {clock(known.seen_ms, '%Y-%m-%d %H:%M')}."
        if known.asleep:
            return f"A robot most alszik. Ébreszd fel, és nyisd meg újra ezt az oldalt. {seen}"
        return f"A robot most nem elérhető. {seen}"
    if not all(connection.desk.can(method.name) for method in (AUDIO_GET, AUDIO_SET)):
        return (
            "Ennek a robotnak a programja még régi ehhez. Frissítés után itt állítható a hallása."
        )
    return connection.desk


def _shown(knob: Knob, value: int) -> str:
    return f"{value}{UNITS.get(knob.unit, '')}"


def _article(knob: Knob, common: Html) -> Html:
    title, meaning = WORDS[knob.name]
    now = f"Most: {_shown(knob, knob.value)}"
    if knob.wanted != knob.value:
        now += f", a mostani válasz után: {_shown(knob, knob.wanted)}"
    # A browser counts the steps from the lowest value. One of the image may lie between two.
    even = all((value - knob.low) % knob.step == 0 for value in (knob.wanted, knob.default))
    entry = tag(
        "input",
        type="number",
        name="value",
        value=str(knob.wanted),
        min=str(knob.low),
        max=str(knob.high),
        step=str(knob.step) if even else "any",
        required=True,
    )
    limits = (
        f"Gyári: {_shown(knob, knob.default)}. Lehet: {knob.low}–{_shown(knob, knob.high)}, "
        f"{knob.step} lépésenként."
    )
    return tag(
        "article",
        tag("h2", title),
        tag("p", tag("b", now)),
        tag("p", meaning),
        tag(
            "form",
            common,
            hidden(name=knob.name),
            tag("label", tag("small", limits), " ", entry),
            tag("button", "Mentés"),
            method="post",
            action="hearing",
        ),
    )


def _tuning(found: Hearing, common: Html) -> Html:
    knobs = [_article(knob, common) for knob in found.knobs.values() if knob.name in WORDS]
    back = tag(
        "form",
        common,
        hidden(factory="1"),
        tag("button", "Gyári értékek"),
        method="post",
        action="hearing",
    )
    return joined(tag("p", UNTIL), *knobs, back)


async def shown(view: View, fields: Fields) -> Html:
    place = view.place(fields)
    told = DONE.get(fields.get("done", ""))
    parts = [tag("p", told, class_="notice")] if told else []
    if len(view.names) > 1:
        robots = [
            tag("option", name, value=robot.device, selected=robot == place)
            for robot, name in view.names.items()
        ]
        choice = tag("label", "Robot ", tag("select", *robots, name="robot"))
        button = tag("button", "Mutasd")
        parts.append(tag("form", choice, button, action="hearing", class_="row"))
    desk = _desk(view, place)
    if isinstance(desk, str):
        return joined(*parts, tag("p", desk))
    found = await desk.hearing()
    if found is None:
        return joined(*parts, tag("p", "A robot most nem válaszolt. Nyisd meg újra ezt az oldalt."))
    common = hidden(token=view.token, robot=place.device, revision=str(found.revision))
    return joined(*parts, _tuning(found, common))


def _number(text: str) -> int | None:
    good = text.isascii() and text.isdigit() and len(text) <= 10
    return int(text) if good else None


async def change(view: View, fields: Fields) -> str:
    if "robot" not in fields:
        raise Missing
    place = view.place(fields)
    done = await _change(view, place, fields)
    return f"hearing?{urlencode({'robot': place.device, 'done': done})}"


async def _change(view: View, place: Place, fields: Fields) -> str:
    """The key of what to tell. The page itself says why a robot is gone."""
    desk = _desk(view, place)
    # The read also settles an earlier change without an outcome.
    found = None if isinstance(desk, str) else await desk.hearing()
    if isinstance(desk, str) or found is None:
        return "gone"
    if _number(fields.get("revision", "")) != found.revision:
        return "stale"
    wanted = None
    if "factory" not in fields:
        knob, value = found.knobs.get(fields.get("name", "")), _number(fields.get("value", ""))
        if knob is None or knob.name not in WORDS:
            raise Missing
        if value is None or not knob.allows(value):
            return "wrong"
        wanted = knob.name, value
    tuned = await desk.tune(found.revision, wanted)
    if isinstance(tuned, Code):
        # What was allowed a moment ago is invalid only if something has changed since the read.
        return {Code.BUSY: "busy", Code.INVALID: "stale"}.get(tuned, "unsure")
    return "waits" if tuned.waits else "saved"
