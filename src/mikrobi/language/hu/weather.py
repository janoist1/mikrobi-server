"""The weather, for the model that words the answer, and the words of a question about it."""

from mikrobi.language.hu.today import WEEKDAYS

UNKNOWN = (
    "Az időjárásról most nincs megbízható adatod. Ha arról kérdeznek, mondd meg, hogy most nem "
    "tudod, és ne találgass."
)
PLACE = "Időjárás a szabadban, otthon."
NO_FORECAST = "Előrejelzésed most nincs."
ONLY_THIS = (
    "Az időjárásról csak ezekből felelj. Amiről itt nincs adat, arról mondd meg, hogy nem tudod. "
    "Ha nem ezt kérdezték, ne említsd."
)
CONDITIONS = {
    "clear-night": "derült", "cloudy": "felhős", "exceptional": "szélsőséges",
    "fog": "ködös", "hail": "jégeső", "lightning": "villámlás", "lightning-rainy": "zivatar",
    "partlycloudy": "részben felhős", "pouring": "felhőszakadás", "rainy": "esős",
    "snowy": "havazás", "snowy-rainy": "havas eső", "sunny": "napos", "windy": "szeles",
    "windy-variant": "szeles és felhős",
}  # fmt: skip
"""By the words of Home Assistant."""
_NEAR = ("Ma", "Holnap", "Holnapután")


def now(said: str) -> str:
    return f"Most: {said}."


def day(ahead: int, weekday: int, said: str) -> str:
    """`ahead` is 0 for today, `weekday` is 0 for Monday."""
    name = WEEKDAYS[weekday]
    near = f"{_NEAR[ahead]} ({name})" if ahead < len(_NEAR) else name.capitalize()
    return f"{near}: {said}."


def degrees(value: int) -> str:
    return f"mínusz {-value} fok" if value < 0 else f"{value} fok"


def at_most(degrees: str) -> str:
    return f"legfeljebb {degrees}"


def at_least(degrees: str) -> str:
    return f"legalább {degrees}"


def chance_of_rain(percent: int) -> str:
    return f"csapadék esélye {percent} százalék"


# The question. Without accents. A bare "esernyő" may answer a riddle, and "mennyi az idő" is the
# clock.

NAMES = ("idojaras", "elorejelz")
"""How words begin, as in WEAR."""
WEAR = ("esernyo", "esokabat", "gumicsizm", "kabat", "sapka")
NEEDS = frozenset("kell kellene vigyek vigyunk vegyek vegyunk erdemes".split())
ASKS = NEEDS | frozenset("milyen mi mennyi hany lesz van fog varhato mondd lehet tudod".split())
KINDS = frozenset("milyen jo szep rossz".split())
WEATHER = frozenset({"ido", "idonk"})
"""Only beside one of KINDS, because it is also the time."""
FALLS = frozenset("esni esik havazni havazik".split())
WILL = "fog"
SKY = FALLS | frozenset(
    "eso ho havazas napos felhos borus szel szeles fujni fuj sutni sut zivatar vihar jegeso".split()
)
WARMTH = frozenset("fok hideg meleg".split())
OUTSIDE = frozenset("kint odakint odakinn holnap holnaputan hetvegen karacsonykor".split())
WHEN = OUTSIDE | frozenset(
    "ma most reggel delelott delutan este ejjel hetfon kedden szerdan csutortokon penteken "
    "szombaton vasarnap".split()
)
VERBS = FALLS | frozenset("van lesz fuj sut".split())
PLAIN = SKY | WARMTH | WHEN | VERBS | frozenset("a az e hany nap nagyon".split())
"""Nothing but these words: "Hány fok van?", but not "Hány fok van a nappaliban?"."""
NOT_ABOUT_IT = frozenset("miert meseben".split())
WHAT_IS = "mi az a"
"""Also in "Mi az az esernyő?"."""
