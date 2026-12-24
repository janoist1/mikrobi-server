"""The date and the time for the model, which has no clock (SV-075)."""

from datetime import datetime

from mikrobi.dialogue.phrases import folded

_DAYS = ("hétfő", "kedd", "szerda", "csütörtök", "péntek", "szombat", "vasárnap")
_MONTHS = (
    "január", "február", "március", "április", "május", "június", "július", "augusztus",
    "szeptember", "október", "november", "december",
)  # fmt: skip
_CHRISTMAS = ("karacson", "szentest", "jezusk")


def weekday(number: int) -> str:
    """Monday is 0."""
    return _DAYS[number]


def today(now: datetime, question: str) -> str:
    """Pre: `now` is in the time zone of the household.

    The nights until Christmas are counted here, because a model often miscounts them.
    """
    said = (
        f"Most {now.year}. {_MONTHS[now.month - 1]} {now.day}., {weekday(now.weekday())}, "
        f"{now.hour} óra {now.minute} perc van. Csak akkor említsd, ha számít."
    )
    if any(word.startswith(_CHRISTMAS) for word in folded(question)):
        said = f"{said} {_christmas(datetime(now.year, now.month, now.day))}"
    return said


def _christmas(day: datetime) -> str:
    if day.month == 12 and day.day in (25, 26):
        return "Ma karácsony van."
    eve = datetime(day.year, 12, 24)
    nights = ((eve if day <= eve else datetime(day.year + 1, 12, 24)) - day).days
    if not nights:
        return "Ma van szenteste."
    return f"Szentestéig, december 24-ig még {nights} éjszakát kell aludni."
