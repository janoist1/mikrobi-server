"""What the robot says about the devices of the home, and the orders that the recognizer knows."""

from mikrobi.language.hu.grammar import accusative, article
from mikrobi.language.hu.numbers import DEGREES, PERCENT, spoken_number

UNAVAILABLE = "Az okosotthon most nem érhető el, próbáld újra kicsit később."
UNRECORDED = (
    "Ezt most nem tudom megcsinálni, mert nem sikerül feljegyeznem. Kérlek, szólj egy felnőttnek!"
)
UNKNOWN = "Ilyen eszközt nem találok az otthoni listában."
CONFUSED = "Ezt nem értettem pontosan. Mondd még egyszer, légyszi!"
ONE_AT_A_TIME = "Egyszerre csak egy dolgot tudok átállítani. Kérd őket külön, légyszi!"
LEFT = "Rendben, így hagyom."
UNSURE = "Nem tudom biztosan, hogy sikerült-e."
GIVEN_UP = "Akkor most nem változtatok semmin. Kérd újra egy mondatban, légyszi!"
DOUBT = "Nem vagyok benne biztos, hogy jól értettem."

LOWER_BY_HALF = "vedd le fél fokkal"
"""An example for the model."""

_DOING = {"heating": "most fűt", "cooling": "most hűt", "idle": "most nem fűt"}
_UNITS = {"°C": DEGREES, "%": PERCENT, "hPa": "hektopascal", "lx": "lux", "ppm": "ppm"}


def _the(name: str) -> str:
    return f"{article(name)} {name}"


def _object(name: str) -> str:
    return f"{article(name)} {accusative(name)}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _amount(value: float, light: bool, case: str = "") -> str:
    return f"{spoken_number(value)} {PERCENT if light else DEGREES}{case}"


def _switch(on: bool, light: bool) -> str:
    if light:
        return "felkapcsol" if on else "lekapcsol"
    return "bekapcsol" if on else "kikapcsol"


# `light` tells a light from a thermostat. A level is a percentage or a temperature.


def switched(name: str, on: bool, *, light: bool) -> str:
    return f"{_cap(_the(name))} {_switch(on, light)}va."


def set_to(name: str, level: float, *, light: bool) -> str:
    return f"{_cap(_the(name))} {_amount(level, light, 'ra')} állítva."


def shall_i_switch(name: str, on: bool, *, light: bool) -> str:
    return f"{_cap(_switch(on, light))}jam {_object(name)}?"


def shall_i_set(name: str, level: float, *, light: bool) -> str:
    return f"{_cap(_amount(level, light, 'ra'))} állítsam {_object(name)}?"


def already_switched(name: str, on: bool, *, light: bool) -> str:
    """With the offer of the opposite."""
    if light:
        now = "ég" if on else "nem ég"
    else:
        now = f"{'be' if on else 'ki'} van kapcsolva"
    return f"{_cap(_the(name))} már {now}. {_cap(_switch(not on, light))}jam?"


def already_set(name: str, level: float, *, light: bool) -> str:
    return f"{_cap(_the(name))} már {_amount(level, light, 'ra')} van állítva."


def thermostat_is_off(name: str) -> str:
    return f"{_cap(_the(name))} ki van kapcsolva. Bekapcsoljam?"


def refused(name: str) -> str:
    return f"Nem sikerült, {_the(name)} nem fogadta el a kérést."


def cannot(name: str) -> str:
    return f"{_cap(_the(name))} ezt nem tudja."


def out_of_bounds(name: str, low: float, high: float, *, light: bool) -> str:
    between = f"{spoken_number(low)} és {_amount(high, light)}"
    return f"{_cap(_the(name))} csak {between} között állítható."


def unreachable(name: str) -> str:
    return f"{_cap(_the(name))} most nem elérhető."


def light_state(name: str, on: bool, level: float | None) -> str:
    the = _cap(_the(name))
    if not on:
        return f"{the} nem ég."
    return f"{the} ég." if level is None else f"{the} ég, {_amount(level, True, 'on')}."


def thermostat_state(
    name: str, on: bool, target: float | None, room: float | None, action: str
) -> str:
    """`action` is the word of Home Assistant for what it does now."""
    the = _cap(_the(name))
    said = "" if room is None else f"Bent {_amount(room, False)} van. "
    if not on:
        return f"{said}{the} ki van kapcsolva."
    if target is None:
        said += f"{the} be van kapcsolva"
    else:
        said += f"{the} {_amount(target, False, 'ra')} van állítva"
    doing = _DOING.get(action)
    return f"{said}, és {doing}." if doing else f"{said}."


def sensor_state(name: str, reading: float, unit: str) -> str:
    """`unit` is the sign of Home Assistant."""
    return f"{_cap(_the(name))} {spoken_number(reading)} {_UNITS.get(unit, '')}".rstrip() + "."


def sensor_text(name: str, value: str) -> str:
    return f"{_cap(_the(name))} értéke: {value}."


def light_orders(name: str) -> tuple[str, ...]:
    """No "kapcsold be" for a light: it already wins too often where "le" was said."""
    return tuple(f"kapcsold {way} {_object(name)}" for way in ("fel", "le", "ki"))


def thermostat_orders(name: str) -> tuple[str, ...]:
    target = _object(name)
    moves = (f"vedd {way} {target}" for way in ("feljebb", "lejjebb", "le"))
    return (*moves, f"kapcsold be {target}", f"kapcsold ki {target}")
