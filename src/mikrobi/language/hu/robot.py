"""What the robot says about its own volume and battery."""

from mikrobi.language.hu.numbers import PERCENT, numeral

HAND_VOLUME = "Ezt a gombbal tudod. Tartsd nyomva, és változik a hangerőm."
HAND_BATTERY = "Ezt a képernyőn látod. Nyomd meg a gombot, és fent megjelenik az akkum."
FAILED = "Most nem sikerült átállítanom a hangerőmet."
SILENT = "Most nem tudom megnézni."
UNMEASURED = "Ezt még nem mértem meg. Kérdezd meg egy kicsit később!"
TOP, BOTTOM = "Ennél hangosabb nem tudok lenni.", "Ennél halkabb nem tudok lenni."


def _percent(level: int) -> str:
    return f"{numeral(level)} {PERCENT}"


def changed(level: int) -> str:
    return f"Rendben, {_percent(level)}."


def already(level: int) -> str:
    return f"Már most is {_percent(level)}."


def loudness(level: int) -> str:
    return f"A hangerőm {_percent(level)}."


def charge(percent: int, charging: bool) -> str:
    cable = ", és a töltőn vagyok" if charging else ""
    return f"Az akkum {_percent(percent)}on áll{cable}."
