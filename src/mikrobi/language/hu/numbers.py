"""Numbers, as they are said and as they are heard."""

from mikrobi.language.text import folded

PERCENT, DEGREES = "százalék", "fok"

_ONES = ("nulla", "egy", "két", "három", "négy", "öt", "hat", "hét", "nyolc", "kilenc")
_TENS = (
    ("", ""), ("tíz", "tizen"), ("húsz", "huszon"), ("harminc", "harminc"),
    ("negyven", "negyven"), ("ötven", "ötven"), ("hatvan", "hatvan"), ("hetven", "hetven"),
    ("nyolcvan", "nyolcvan"), ("kilencven", "kilencven"),
)  # fmt: skip


def numeral(number: int) -> str:
    if number < 10:
        return _ONES[number]
    if number < 100:
        tens, ones = divmod(number, 10)
        return _TENS[tens][1] + _ONES[ones] if ones else _TENS[tens][0]
    if number < 1000:
        hundreds, rest = divmod(number, 100)
        head = "száz" if hundreds == 1 else _ONES[hundreds] + "száz"
        return head + numeral(rest) if rest else head
    return str(number)


def spoken_number(value: float) -> str:
    """Before a noun: 22 is "huszonkét", 20.8 is "húsz egész nyolc tized"."""
    whole, tenth = divmod(round(abs(value) * 10), 10)
    sign = "mínusz " if value < 0 and (whole or tenth) else ""
    if tenth == 0:
        return sign + numeral(whole)
    if tenth == 5:
        return sign + (f"{numeral(whole)} és fél" if whole else "fél")
    return f"{sign}{numeral(whole)} egész {_ONES[tenth]} tized"


def forms(number: int) -> tuple[str, ...]:
    """Without accents. Both "két" and "kettő"."""
    (form,) = folded(numeral(number))
    return (form, f"{form}to") if form.endswith("ket") else (form,)


def with_stem(form: str) -> str:
    """The stem of "with it": "hússz(al)", "néggy(el)", "ötvenn(el)", "kettőv(el)"."""
    if form[-1] in "aeiou":
        return form + "v"
    return form[:-1] + form[-2:] if form.endswith(("sz", "gy")) else form + form[-1]


# A half. Without its accent "fél" is "fel", which is "up".

HALF, HALF_TO = "½", "½ra"
"""How a "fél" and a "félre" that are surely no "fel" are written from here on."""
HALF_OR_UP, HALF_OR_UP_TO = "fel", "felre"
AND = "es"
"""In "húsz és fél"."""

CASES = frozenset(folded("ra re on en an nál nél val vel cal zal zel tel nel szal"))
"""They may stand apart from a number in digits. "húszra" or "hússzal" is no count of something."""
NO_NUMBERS = frozenset({"hát", "őt"})
"""Without accents they are "hat" and "öt"."""


def half(word: str) -> str | None:
    if word.startswith("fél") and folded(word) in (("fel",), ("felre",), ("felen",)):
        return HALF if word == "fél" else HALF_TO
    return None


def spelled() -> dict[str, tuple[float, bool]]:
    """The value of each word without accents, and whether it has one of CASES."""
    found: dict[str, tuple[float, bool]] = {
        "masfel": (1.5, False), "masfelre": (1.5, True), "husszal": (20, True),
    }  # fmt: skip
    for number in range(101):
        for one in forms(number):
            found[one] = number, False
            if number != 1:  # "egyre" and "egyen" are other words.
                found |= {one + case: (number, True) for case in CASES}
    return found
