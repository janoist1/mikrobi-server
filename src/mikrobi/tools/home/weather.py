"""The weather of one household, from its one weather entity in Home Assistant. Read-only (SV-075).

    sky = Sky(entity(raw), assistant)
    work = sky.look(question, now)      # None if the question is not about the weather
    await work                          # what the model is told, in at most 3 s

The model words the answer. It gets numbers and words of this file only, no text of the other
side. If the state is missing, old or unavailable it is told that nothing is known, and a day
without a forecast is never filled in.
"""

from asyncio import TaskGroup
from collections.abc import Callable, Coroutine, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from mikrobi.dialogue.prompt.today import weekday
from mikrobi.identity.principals import Redacted
from mikrobi.tools.home.devices import DevicesError, folded, is_entity
from mikrobi.tools.home.speech import State

DOMAIN = "weather"
OLD_S = 6 * 3_600  # Home Assistant reports the entity at each update, usually every hour.
AHEAD = 6  # Days after today.

_CONDITIONS = {
    "clear-night": "derült", "cloudy": "felhős", "exceptional": "szélsőséges",
    "fog": "ködös", "hail": "jégeső", "lightning": "villámlás", "lightning-rainy": "zivatar",
    "partlycloudy": "részben felhős", "pouring": "felhőszakadás", "rainy": "esős",
    "snowy": "havazás", "snowy-rainy": "havas eső", "sunny": "napos", "windy": "szeles",
    "windy-variant": "szeles és felhős",
}  # fmt: skip
_NEAR = ("Ma", "Holnap", "Holnapután")

UNKNOWN = (
    "Az időjárásról most nincs megbízható adatod. Ha arról kérdeznek, mondd meg, hogy most nem "
    "tudod, és ne találgass."
)
_ONLY = (
    "Az időjárásról csak ezekből felelj. Amiről itt nincs adat, arról mondd meg, hogy nem tudod. "
    "Ha nem ezt kérdezték, ne említsd."
)
_NO_FORECAST = "Előrejelzésed most nincs."

# Which questions get the data. One too many costs a request in the own network, and the model is
# told to leave it out. A bare "esernyő" may answer a riddle, and "mennyi az idő" is the clock.
_NAMES = ("idojaras", "elorejelz")
_WEAR = ("esernyo", "esokabat", "gumicsizm", "kabat", "sapka")
_NEEDS = frozenset("kell kellene vigyek vigyunk vegyek vegyunk erdemes".split())
_ASKS = _NEEDS | frozenset("milyen mi mennyi hany lesz van fog varhato mondd lehet tudod".split())
_KINDS = frozenset("milyen jo szep rossz".split())
_FALLS = frozenset("esni esik havazni havazik".split())
_SKY = _FALLS | frozenset(
    "eso ho havazas napos felhos borus szel szeles fujni fuj sutni sut zivatar vihar jegeso".split()
)
_WARMTH = frozenset("fok hideg meleg".split())
_OUTSIDE = frozenset("kint odakint odakinn holnap holnaputan hetvegen karacsonykor".split())
_WHEN = _OUTSIDE | frozenset(
    "ma most reggel delelott delutan este ejjel hetfon kedden szerdan csutortokon penteken "
    "szombaton vasarnap".split()
)
_VERBS = _FALLS | frozenset("van lesz fuj sut".split())
# Nothing but these words: "Hány fok van?", but not "Hány fok van a nappaliban?".
_PLAIN = _SKY | _WARMTH | _WHEN | _VERBS | frozenset("a az e hany nap nagyon".split())
_NOT = frozenset("miert meseben".split())


def about(text: str) -> bool:
    """Sentence by sentence: "Mi lesz holnap ebédre? Meleg leves?" is not about warmth."""
    return any(map(_about, text.replace("!", ".").replace("?", "?.").split(".")))


def _about(sentence: str) -> bool:
    spoken = folded(sentence).split()
    said = set(spoken)
    if said & _NOT or "mi az a" in " ".join(spoken):  # "Mi az az esernyő?"
        return False
    asks = bool(said & _ASKS)
    if asks and any(word.startswith(_NAMES) for word in spoken):
        return True
    if said & _NEEDS and any(word.startswith(_WEAR) for word in spoken):
        return True
    if said & _KINDS and said & {"ido", "idonk"}:
        return True
    if said & _FALLS and ("fog" in said or "?" in sentence):
        return True
    if (asks or "?" in sentence) and said <= _PLAIN and said & _VERBS and said & (_SKY | _WARMTH):
        return True
    return asks and bool(said & _SKY and said & _WHEN or said & _WARMTH and said & _OUTSIDE)


class Reader(Protocol):
    """No method raises for a fault of the network or of the other side."""

    async def read(self, entity: str) -> State | None: ...

    async def forecast(self, entity: str) -> Sequence[object] | None:
        """The daily one, as it came."""
        ...


def entity(raw: object) -> str:
    if type(raw) is not str or not is_entity(raw, DOMAIN):
        raise DevicesError("ENTITY")
    return raw


class Sky(Redacted):
    def __init__(self, entity: str, reader: Reader) -> None:
        self._entity = entity
        self._reader = reader

    def look(self, question: str, now: Callable[[], datetime]) -> Coroutine[Any, Any, str] | None:
        return self._read(now) if about(question) else None

    async def _read(self, now: Callable[[], datetime]) -> str:
        """Both at once, so together they take as long as the limit of one."""
        async with TaskGroup() as both:
            state = both.create_task(self._reader.read(self._entity))
            days = both.create_task(self._reader.forecast(self._entity))
        return describe(state.result(), days.result(), now())


def describe(state: State | None, forecast: Sequence[object] | None, now: datetime) -> str:
    """Pre: `now` is in the time zone of the household."""
    if state is None or not state.known or not _fresh(state.reported, now):
        return UNKNOWN
    celsius = state.attributes.get("temperature_unit") == "°C"
    present = [_CONDITIONS.get(state.value, ""), _degrees(state.attributes, "temperature", celsius)]
    lines = [f"Most: {said}." if (said := ", ".join(filter(None, present))) else ""]
    days: dict[int, str] = {}
    for entry in forecast or ():
        if isinstance(entry, Mapping) and (ahead := _ahead(entry.get("datetime"), now)) is not None:
            if ahead not in days and (said := _day(entry, celsius)):
                name = weekday((now.weekday() + ahead) % 7)
                near = f"{_NEAR[ahead]} ({name})" if ahead < len(_NEAR) else name.capitalize()
                days[ahead] = f"{near}: {said}."
    lines += [days[ahead] for ahead in sorted(days)] or [_NO_FORECAST]
    if not days and not lines[0]:
        return UNKNOWN
    return " ".join(filter(None, ("Időjárás a szabadban, otthon.", *lines, _ONLY)))


def _time(raw: object, now: datetime) -> datetime | None:
    """In the zone of `now`. Without a zone of its own it is a local one."""
    if not isinstance(raw, str):
        return None
    try:
        at = datetime.fromisoformat(raw)
        return at.replace(tzinfo=now.tzinfo) if at.tzinfo is None else at.astimezone(now.tzinfo)
    except (ValueError, OverflowError):
        return None


def _fresh(reported: str, now: datetime) -> bool:
    at = _time(reported, now)
    return at is not None and now.timestamp() - at.timestamp() <= OLD_S


def _ahead(raw: object, now: datetime) -> int | None:
    if (at := _time(raw, now)) is None:
        return None
    ahead = (at.date() - now.date()).days
    return ahead if 0 <= ahead <= AHEAD else None


def _number(values: Mapping[str, object], name: str, low: int, high: int) -> int | None:
    value = values.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return round(value) if low <= value <= high else None  # Also none for NaN.


def _signed(degrees: int) -> str:
    return f"mínusz {-degrees}" if degrees < 0 else str(degrees)


def _degrees(values: Mapping[str, object], name: str, celsius: bool) -> str:
    value = _number(values, name, -60, 60) if celsius else None
    return "" if value is None else f"{_signed(value)} fok"


def _day(entry: Mapping[str, object], celsius: bool) -> str:
    condition, chance = entry.get("condition"), _number(entry, "precipitation_probability", 0, 100)
    high, low = _degrees(entry, "temperature", celsius), _degrees(entry, "templow", celsius)
    return ", ".join(
        filter(
            None,
            (
                _CONDITIONS.get(condition, "") if isinstance(condition, str) else "",
                high and f"legfeljebb {high}",
                low and f"legalább {low}",
                "" if chance is None else f"csapadék esélye {chance} százalék",
            ),
        )
    )
