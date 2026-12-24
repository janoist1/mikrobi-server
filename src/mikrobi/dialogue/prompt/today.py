"""The date and the time for the model, which has no clock (SV-075)."""

from datetime import datetime

from mikrobi.language import pack
from mikrobi.language.text import folded


def weekday(number: int) -> str:
    """Only for tools/home/weather.py, until SV-079 has moved its words. Then delete it."""
    return pack.today.WEEKDAYS[number]


def today(now: datetime, question: str) -> str:
    """Pre: `now` is in the time zone of the household.

    The nights until Christmas are counted here, because a model often miscounts them.
    """
    said = pack.today.now(now)
    if any(word.startswith(pack.today.CHRISTMAS) for word in folded(question)):
        said = f"{said} {_christmas(datetime(now.year, now.month, now.day))}"
    return said


def _christmas(day: datetime) -> str:
    if day.month == 12 and day.day in (25, 26):
        return pack.today.IS_CHRISTMAS
    eve = datetime(day.year, 12, 24)
    nights = ((eve if day <= eve else datetime(day.year + 1, 12, 24)) - day).days
    return pack.today.until_christmas_eve(nights) if nights else pack.today.IS_CHRISTMAS_EVE
