"""The weather of one household, from its one weather entity in Home Assistant. Read-only (SV-075).

    sky = Sky(entity(raw), assistant)
    work = sky.look(question, now)      # None if the question is not about the weather
    await work                          # what the model is told, in at most 3 s

The model words the answer. It gets numbers and words of the pack only, no text of the other
side. If the state is missing, old or unavailable it is told that nothing is known, and a day
without a forecast is never filled in.
"""

from asyncio import TaskGroup
from collections.abc import Callable, Coroutine, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from mikrobi.identity.principals import Redacted
from mikrobi.language import pack
from mikrobi.tools.home.devices import DevicesError, is_entity, plain
from mikrobi.tools.home.speech import State

DOMAIN = "weather"
OLD_S = 6 * 3_600  # Home Assistant reports the entity at each update, usually every hour.
AHEAD = 6  # Days after today.

# Which questions get the data. One too many costs a request in the own network, and the model is
# told to leave it out.


def about(text: str) -> bool:
    """Sentence by sentence: a warm soup for tomorrow is not about warmth."""
    return any(map(_about, text.replace("!", ".").replace("?", "?.").split(".")))


def _about(sentence: str) -> bool:
    w = pack.weather
    spoken = plain(sentence).split()
    said = set(spoken)
    if said & w.NOT_ABOUT_IT or w.WHAT_IS in " ".join(spoken):
        return False
    asks = bool(said & w.ASKS)
    if asks and any(word.startswith(w.NAMES) for word in spoken):
        return True
    if said & w.NEEDS and any(word.startswith(w.WEAR) for word in spoken):
        return True
    if said & w.KINDS and said & w.WEATHER:
        return True
    if said & w.FALLS and (w.WILL in said or "?" in sentence):
        return True
    if (
        (asks or "?" in sentence)
        and said <= w.PLAIN
        and said & w.VERBS
        and said & (w.SKY | w.WARMTH)
    ):
        return True
    return asks and bool(said & w.SKY and said & w.WHEN or said & w.WARMTH and said & w.OUTSIDE)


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
        return pack.weather.UNKNOWN
    celsius = state.attributes.get("temperature_unit") == "°C"
    present = [
        pack.weather.CONDITIONS.get(state.value, ""),
        _degrees(state.attributes, "temperature", celsius),
    ]
    lines = [pack.weather.now(said) if (said := ", ".join(filter(None, present))) else ""]
    days: dict[int, str] = {}
    for entry in forecast or ():
        if isinstance(entry, Mapping) and (ahead := _ahead(entry.get("datetime"), now)) is not None:
            if ahead not in days and (said := _day(entry, celsius)):
                days[ahead] = pack.weather.day(ahead, (now.weekday() + ahead) % 7, said)
    lines += [days[ahead] for ahead in sorted(days)] or [pack.weather.NO_FORECAST]
    if not days and not lines[0]:
        return pack.weather.UNKNOWN
    return " ".join(filter(None, (pack.weather.PLACE, *lines, pack.weather.ONLY_THIS)))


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


def _degrees(values: Mapping[str, object], name: str, celsius: bool) -> str:
    value = _number(values, name, -60, 60) if celsius else None
    return "" if value is None else pack.weather.degrees(value)


def _day(entry: Mapping[str, object], celsius: bool) -> str:
    condition, chance = entry.get("condition"), _number(entry, "precipitation_probability", 0, 100)
    high, low = _degrees(entry, "temperature", celsius), _degrees(entry, "templow", celsius)
    return ", ".join(
        filter(
            None,
            (
                pack.weather.CONDITIONS.get(condition, "") if isinstance(condition, str) else "",
                high and pack.weather.at_most(high),
                low and pack.weather.at_least(low),
                "" if chance is None else pack.weather.chance_of_rain(chance),
            ),
        )
    )
