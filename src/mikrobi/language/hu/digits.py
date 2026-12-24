"""Hungarian numbers up to 1000, however a recognizer writes them. Words are without accents."""

from collections.abc import Iterable

from mikrobi.language.text import Words, folded

_ONES = folded("egy kettő három négy öt hat hét nyolc kilenc")
_TENS = folded("tíz húsz harminc negyven ötven hatvan hetven nyolcvan kilencven")
_BEFORE_ONES = {"tiz": "tizen", "husz": "huszon"}
HUNDRED, THOUSAND = "szaz", "ezer"
_MORE = (*_TENS, *_BEFORE_ONES.values(), HUNDRED, THOUSAND, "millio")


def _with_two(at: int, word: str) -> tuple[str, ...]:
    return (word, "ket") if at == 2 else (word,)


def _table() -> dict[str, str]:
    ones = {word: at for at, one in enumerate(_ONES, 1) for word in _with_two(at, one)}
    small = dict(ones)
    for ten, word in enumerate(_TENS, 1):
        small[word] = 10 * ten
        stem = _BEFORE_ONES.get(word, word)
        small |= {stem + one: 10 * ten + at for one, at in ones.items()}
    hundreds = {HUNDRED: 100} | {one + HUNDRED: 100 * at for one, at in ones.items()}
    large = {
        hundred + rest: size + at
        for hundred, size in hundreds.items()
        for rest, at in ({"": 0} | small).items()
    }
    values = {"nulla": 0, THOUSAND: 1000} | small | large
    return {word: str(value) for word, value in values.items()}


_VALUES = _table()


def value(word: str) -> str | None:
    """Its digits. "23" and "huszonharom" are the same number."""
    return str(int(word)) if word.isdecimal() and len(word) < 10 else _VALUES.get(word)


def in_digits(spoken: Iterable[str]) -> Words:
    return tuple(value(word) or word for word in spoken)


def goes_on(word: str) -> bool:
    """Whether another part of the number may follow: "húsz", "száz", "20", but not "0" or "3"."""
    return word.endswith(_MORE) or (word.isdecimal() and word.endswith("0") and int(word) > 0)
