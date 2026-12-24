"""Words, clauses and runs of words, whatever the language. The package tells the source."""

from collections.abc import Iterable
from unicodedata import normalize

type Words = tuple[str, ...]

_PAUSES = str.maketrans(".!?;:,…–—", "|" * 9)
_MARKS = dict.fromkeys(range(0x300, 0x370))


def words(text: str) -> tuple[str, ...]:
    """A letter and its accent may come as two characters."""
    text = normalize("NFC", text).lower()
    return tuple("".join(c if c.isalnum() or c == "_" else " " for c in text).split())


def folded(text: str) -> tuple[str, ...]:
    """The words without accents, about which recognizers are not consistent.

    Not NFKD, which would also take "½" and "m²" apart.
    """
    return words(normalize("NFD", text).translate(_MARKS))


def phrases(*texts: str) -> frozenset[Words]:
    return frozenset(folded(text) for text in texts)


def clauses(text: str) -> list[Words]:
    """What stands between two punctuation marks. A recognizer may leave them all out."""
    return [spoken for part in text.translate(_PAUSES).split("|") if (spoken := folded(part))]


def without(spoken: Words, extra: Iterable[Words]) -> Words:
    """`spoken` with every phrase of `extra` taken out."""
    left: Words = ()
    at = 0
    longest = sorted(extra, key=len, reverse=True)
    while at < len(spoken):
        size = next((len(p) for p in longest if spoken[at : at + len(p)] == p), 0)
        left += () if size else spoken[at : at + 1]
        at += size or 1
    return left
