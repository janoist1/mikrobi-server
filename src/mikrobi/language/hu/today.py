"""The date and the time in words, and the wait for Christmas."""

from datetime import datetime

WEEKDAYS = ("hétfő", "kedd", "szerda", "csütörtök", "péntek", "szombat", "vasárnap")
"""Monday is the first."""
_MONTHS = (
    "január", "február", "március", "április", "május", "június", "július", "augusztus",
    "szeptember", "október", "november", "december",
)  # fmt: skip

CHRISTMAS = ("karacson", "szentest", "jezusk")
"""How words about it begin, without accents."""
IS_CHRISTMAS = "Ma karácsony van."
IS_CHRISTMAS_EVE = "Ma van szenteste."


def now(at: datetime) -> str:
    return (
        f"Most {at.year}. {_MONTHS[at.month - 1]} {at.day}., {WEEKDAYS[at.weekday()]}, "
        f"{at.hour} óra {at.minute} perc van. Csak akkor említsd, ha számít."
    )


def until_christmas_eve(nights: int) -> str:
    return f"Szentestéig, december 24-ig még {nights} éjszakát kell aludni."
