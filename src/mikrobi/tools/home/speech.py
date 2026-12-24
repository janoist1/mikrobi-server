"""What the robot says about a device, and what the words of a request ask for.

Numbers, article, accusative, sentences and the command examples are ported from
main/xiaozhi-server/plugins_func/functions/home_control_core.py of xiaozhi-esp32-server at
d1aba69bfca30668470611f6495ef3b90a7ada32 (provenance record home-control-formatting).
Modified for Mikrobi: types, a question for each step, and "up/down" beside "on/off". The check
of the heard words is new. That source is under these terms:

MIT License

Copyright (c) 2025 xinnan-tech

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from mikrobi.identity.principals import Redacted
from mikrobi.media.endpoint.hungarian import words
from mikrobi.tools.home.devices import Device, Kind, folded

UNAVAILABLE = "Az okosotthon most nem érhető el, próbáld újra kicsit később."
UNKNOWN = "Ilyen eszközt nem találok az otthoni listában."
CONFUSED = "Ezt nem értettem pontosan. Mondd még egyszer, légyszi!"
ONE_AT_A_TIME = "Egyszerre csak egy dolgot tudok átállítani. Kérd őket külön, légyszi!"
LEFT = "Rendben, így hagyom."
UNSURE = "Nem tudom biztosan, hogy sikerült-e."
DOUBT = "Nem vagyok benne biztos, hogy jól értettem."

_VOWELS = "aáeéiíoóöőuúüű"
_FRONT = frozenset("eéiíöőüű")


@dataclass(frozen=True, slots=True, repr=False)
class State(Redacted):
    """What Home Assistant says about one entity."""

    value: str
    attributes: Mapping[str, object]

    @property
    def known(self) -> bool:
        return self.value not in ("", "unknown", "unavailable")

    @property
    def on(self) -> bool:
        return self.value != "off"

    def number(self, name: str) -> float | None:
        return _number(self.attributes.get(name))


@dataclass(frozen=True, slots=True, repr=False)
class Step(Redacted):
    """One absolute change, so that a second one of the same kind would change nothing.

    `level` is a percentage or a temperature. Without it `on` tells the power.
    """

    device: Device
    on: bool = True
    level: float | None = None

    @property
    def service(self) -> tuple[str, dict[str, object]]:
        if self.level is None:
            return ("turn_on" if self.on else "turn_off"), {}
        if self.device.kind is Kind.LIGHT:
            return "turn_on", {"brightness_pct": round(self.level)}
        return "set_temperature", {"temperature": self.level}

    def holds(self, state: State) -> bool:
        if not state.known:
            return False
        if self.level is None:
            return state.on == self.on
        now = level(self.device, state)
        return now is not None and abs(now - self.level) <= self.device.kind.tolerance


def level(device: Device, state: State) -> float | None:
    """The brightness of a light that is on, or the target of a thermostat."""
    if device.kind is Kind.CLIMATE:
        return state.number("temperature")
    raw = state.number("brightness") if state.on else None
    return None if raw is None else max(1, round(raw * 100 / 255))


# What was heard


class Way(Enum):
    UP = "up"
    DOWN = "down"


# Without accents, because recognizers are not consistent about them. "fél" is told apart below.
_NOT = frozenset({"ne", "nehogy", "megse", "megsem"})
_UP = frozenset({"fel", "fol", "tobb"})
_DOWN = frozenset({"le", "kevesebb"})
_UP_STEMS = (
    "feljebb", "foljebb", "felvesz", "felvenn", "emeld", "emelj", "emeln", "megemel", "felemel",
    "novel", "melegebb", "magasabb", "vilagosabb", "fenyesebb", "erosebb",
)  # fmt: skip
_DOWN_STEMS = (
    "lejjebb", "lejebb", "levesz", "levenn", "csokkent", "hidegebb", "huvosebb", "alacsonyabb",
    "sotetebb", "halvanyabb", "gyengebb",
)  # fmt: skip
_ON_STEMS = ("felkapcs", "folkapcs", "bekapcs", "gyujts", "felgyujt", "meggyujt")
_OFF_STEMS = ("lekapcs", "kikapcs", "olts", "leolt", "elolt")


def ways(heard: str, *, power: bool) -> frozenset[Way]:
    """Every direction that the words name. "be" and "ki" name one only for the power."""
    found = set()
    spoken = words(heard)
    for word, following in zip(spoken, (*spoken[1:], ""), strict=True):
        plain = folded(word)
        if plain == "fel" and (word == "fél" or following.startswith("fok")):
            continue  # Half a degree.
        up, down = (_ON_STEMS, _OFF_STEMS) if power else (_UP_STEMS, _DOWN_STEMS)
        if plain in _UP or plain.startswith(up) or (power and plain == "be"):
            found.add(Way.UP)
        if plain in _DOWN or plain.startswith(down) or (power and plain == "ki"):
            found.add(Way.DOWN)
    return frozenset(found)


def forbids(heard: str) -> bool:
    return not _NOT.isdisjoint(folded(heard).split())


def names_level(heard: str, level: float) -> bool:
    """Whether the words have this number, in digits or spelled out."""
    spoken = folded(spoken_number(level))
    forms = [spoken, f"{level:g}".replace(".", " ")]
    if spoken.endswith("ket"):
        forms.append(f"{spoken}to")
    if level % 1 == 0.5:
        forms.append(f"{int(level)} es fel")
    return any(f" {form} " in f" {folded(heard)} " for form in forms)


_POLITE = frozenset("koszi koszonom kerlek legyszi mikrobi robi robot".split())
_YES = frozenset("igen ja aha persze jo oke rendben nana".split())
_NO = frozenset("nem ne megse megsem hagyd".split())


def verdict(heard: str) -> bool | None:
    """A plain yes or no to a question of ours. Anything else is a new request."""
    spoken = frozenset(folded(heard).split()) - _POLITE
    if spoken and spoken <= _YES:
        return True
    return False if spoken and spoken <= _NO else None


# What is said


def article(word: str) -> str:
    return "az" if word[:1].lower() in _VOWELS else "a"


def _the(device: Device) -> str:
    return f"{article(device.name)} {device.name}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def accusative(name: str) -> str:
    """Of the last word: "kis lámpa" becomes "kis lámpát"."""
    head, _, word = name.rpartition(" ")
    low = word.lower()
    if low[-1] == "a":
        word = word[:-1] + "át"
    elif low[-1] == "e":
        word = word[:-1] + "ét"
    elif low[-1] in _VOWELS or low.endswith(("s", "z", "n", "ny", "l", "ly", "r", "j")):
        word += "t"
    else:
        last = next((letter for letter in reversed(low) if letter in _VOWELS), "a")
        word += ("öt" if last in "öőüű" else "et") if last in _FRONT else "ot"
    return f"{head} {word}" if head else word


_ONES = ("nulla", "egy", "két", "három", "négy", "öt", "hat", "hét", "nyolc", "kilenc")
_TENS = (
    ("", ""), ("tíz", "tizen"), ("húsz", "huszon"), ("harminc", "harminc"),
    ("negyven", "negyven"), ("ötven", "ötven"), ("hatvan", "hatvan"), ("hetven", "hetven"),
    ("nyolcvan", "nyolcvan"), ("kilencven", "kilencven"),
)  # fmt: skip


def _whole(number: int) -> str:
    if number < 10:
        return _ONES[number]
    if number < 100:
        tens, ones = divmod(number, 10)
        return _TENS[tens][1] + _ONES[ones] if ones else _TENS[tens][0]
    if number < 1000:
        hundreds, rest = divmod(number, 100)
        head = "száz" if hundreds == 1 else _ONES[hundreds] + "száz"
        return head + _whole(rest) if rest else head
    return str(number)


def spoken_number(value: float) -> str:
    """Before a noun: 22 is "huszonkét", 20.8 is "húsz egész nyolc tized"."""
    whole, tenth = divmod(round(abs(value) * 10), 10)
    sign = "mínusz " if value < 0 and (whole or tenth) else ""
    if tenth == 0:
        return sign + _whole(whole)
    if tenth == 5:
        return sign + (f"{_whole(whole)} és fél" if whole else "fél")
    return f"{sign}{_whole(whole)} egész {_ONES[tenth]} tized"


def _number(value: object) -> float | None:
    """States are text and attributes are numbers. Not NaN and not infinite."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if abs(number) < 1e9 else None


def _amount(device: Device, value: float, case: str) -> str:
    unit = "százalék" if device.kind is Kind.LIGHT else "fok"
    return f"{spoken_number(value)} {unit}{case}"


def _switched(step: Step) -> str:
    if step.device.kind is Kind.CLIMATE:
        return "bekapcsol" if step.on else "kikapcsol"
    return "felkapcsol" if step.on else "lekapcsol"


def done(step: Step) -> str:
    the = _cap(_the(step.device))
    if step.level is None:
        return f"{the} {_switched(step)}va."
    return f"{the} {_amount(step.device, step.level, 'ra')} állítva."


def question(step: Step) -> str:
    device = step.device
    target = f"{article(device.name)} {accusative(device.name)}"
    if step.level is None:
        return f"{_cap(_switched(step))}jam {target}?"
    return f"{_cap(_amount(device, step.level, 'ra'))} állítsam {target}?"


def already(step: Step) -> str:
    """A light that is asked for what it is already: often a "le" that was heard as "fel"."""
    the = _cap(_the(step.device))
    if step.level is not None:
        return f"{the} már {_amount(step.device, step.level, 'ra')} van állítva."
    opposite = f"{_cap(_switched(Step(step.device, not step.on)))}jam?"
    if step.device.kind is Kind.LIGHT:
        return f"{the} már {'ég' if step.on else 'nem ég'}. {opposite}"
    return f"{the} már {'be' if step.on else 'ki'} van kapcsolva. {opposite}"


def refused(device: Device) -> str:
    return f"Nem sikerült, {_the(device)} nem fogadta el a kérést."


def cannot(device: Device) -> str:
    return f"{_cap(_the(device))} ezt nem tudja."


def out_of_bounds(device: Device) -> str:
    low, high = spoken_number(device.low), _amount(device, device.high, "")
    return f"{_cap(_the(device))} csak {low} és {high} között állítható."


_DOING = {"heating": "most fűt", "cooling": "most hűt", "idle": "most nem fűt"}
_UNITS = {"°C": "fok", "%": "százalék", "hPa": "hektopascal", "lx": "lux", "ppm": "ppm"}


def status(device: Device, state: State) -> str:
    the = _cap(_the(device))
    if not state.known:
        return f"{the} most nem elérhető."
    if device.kind is Kind.LIGHT:
        if not state.on:
            return f"{the} nem ég."
        now = level(device, state)
        return f"{the} ég." if now is None else f"{the} ég, {_amount(device, now, 'on')}."
    if device.kind is Kind.CLIMATE:
        room, target = state.number("current_temperature"), level(device, state)
        said = "" if room is None else f"Bent {_amount(device, room, '')} van. "
        if not state.on:
            return f"{said}{the} ki van kapcsolva."
        doing = _DOING.get(str(state.attributes.get("hvac_action")))
        said += (
            f"{the} be van kapcsolva"
            if target is None
            else (f"{the} {_amount(device, target, 'ra')} van állítva")
        )
        return f"{said}, és {doing}." if doing else f"{said}."
    reading = _number(state.value)
    if reading is None:
        return f"{the} értéke: {state.value[:40]}."
    unit = _UNITS.get(str(state.attributes.get("unit_of_measurement")), "")
    return f"{the} {spoken_number(reading)} {unit}".rstrip() + "."


def examples(device: Device) -> tuple[str, ...]:
    """Commands for the recognizer, each direction as often as its opposite.

    Whole phrases, because it confuses a "le" or "fel" that stands alone. No "kapcsold be" for a
    light: it already wins too often where "le" was said.
    """
    target = f"{article(device.name)} {accusative(device.name)}"
    if device.kind is Kind.LIGHT:
        return tuple(f"kapcsold {way} {target}" for way in ("fel", "le", "ki"))
    if device.kind is Kind.CLIMATE:
        moves = [f"vedd {way} {target}" for way in ("feljebb", "lejjebb", "le")]
        return (*moves, f"kapcsold be {target}", f"kapcsold ki {target}")
    return (device.name,)
