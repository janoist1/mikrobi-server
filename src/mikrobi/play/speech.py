"""What a sentence says in the end, after a no, a correction or a choice between two things."""

from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.language import pack
from mikrobi.language.hu import play as lang
from mikrobi.language.text import Words, words

LONGEST = 300
"""Characters. Nobody needs more for a move, and so every check stays cheap."""

_PAUSES = str.maketrans(".!?;:,…–—\n", "|" * 10)


@dataclass(frozen=True, slots=True)
class Said[T]:
    value: T | None = None
    doubt: bool = False
    """It was denied, is one of several, or its correction is still to come."""
    left: Words = ()
    """Words beside it that the reader does not know."""
    replaced: T | None = None
    """What stood before a correction."""


type Reader[T] = Callable[[Words], tuple[list[T], Words]]
"""What a few words name, and the words that it does not know."""


def finished(text: str) -> bool:
    """Whether the last word can end a sentence."""
    said = words(text)
    before = said[-2] if len(said) > 1 else ""
    return bool(said) and not pack.endpoint.leaves_open(said[-1], before)


def corrects(text: str) -> bool:
    """Whether something in it takes back what was said before."""
    return any(lang.fold(word) in lang.CORRECTIONS | lang.NOT for word in words(text))


def settle[T](text: str, read: Reader[T], join: Callable[[T, T], T | None]) -> Said[T]:
    """`join` puts two values together that were said one after the other. None if it cannot."""
    if len(text) > LONGEST:
        return Said()
    walk = _Walk(read, join)
    for piece, corrects in _pieces(text):
        walk.take(piece, corrects)
    open_end = walk.corrects or text.rstrip().endswith(("…", "..."))
    doubt = walk.doubt or (open_end and walk.value is not None)
    return Said(walk.value, doubt, walk.left, walk.replaced)


def _pieces(text: str) -> list[tuple[Words, bool]]:
    """The clauses, cut again at each correction, and whether one stands before the piece."""
    found: list[tuple[Words, bool]] = []
    for clause in _clauses(text):
        piece: Words = ()
        corrects = False
        for word in clause:
            key = lang.fold(word)
            if key in lang.REASONS:
                break
            if key in lang.CORRECTIONS:
                found.append((piece, corrects))
                piece, corrects = (), True
            else:
                piece += (word,)
        found.append((piece, corrects))
    return found


def _clauses(text: str) -> list[Words]:
    asks = text.rstrip().endswith("?")
    text = text.replace(f", {lang.THAT}", f" {lang.THAT}")
    clauses = [said for part in text.translate(_PAUSES).split("|") if (said := _words(part))]
    if asks and clauses:
        last = tuple(lang.fold(word) for word in clauses[-1])
        size = next((size for size in (2, 1) if last[-size:] in lang.TAGS), 0)
        if size and (len(clauses) > 1 or len(last) > size):
            clauses[-1] = clauses[-1][:-size]
    return clauses


def _words(text: str) -> Words:
    said: Words = ()
    for word in words(text):
        after_digit = bool(said) and said[-1][-1].isdigit()
        if word != lang.WELL and not (after_digit and lang.fold(word) in lang.DIGIT_ENDINGS):
            said += (word,)
    return said


class _Walk[T]:
    def __init__(self, read: Reader[T], join: Callable[[T, T], T | None]) -> None:
        self._read, self._join = read, join
        self.value: T | None = None
        self.replaced: T | None = None
        self.doubt = self.corrects = self._choice = False
        self.left: Words = ()

    def take(self, piece: Words, corrects: bool) -> None:
        # "A or rather B" is still a choice.
        self.corrects = self.corrects or (corrects and not self._choice)
        self._choice = bool(piece) and piece[-1] == lang.OR
        no = next((at for at, word in enumerate(piece) if lang.fold(word) in lang.NOT), None)
        if no is None:
            self._name(piece)
        else:
            self._deny(piece[:no], piece[no + 1 :])

    def _deny(self, before: Words, after: Words) -> None:
        earlier, left = self._read(before)
        later, rest = self._read(after)
        if not later and not rest:  # A bare no, about what was said until now.
            self._name(before)
            self.corrects = True
        elif earlier:  # "A not B" can mean either one when its pauses are lost.
            self.value, self.doubt = earlier[-1], True
        elif later:
            self.left += left
            if self.value is None or self.value in later:
                self.value, self.doubt = None, True

    def _name(self, piece: Words) -> None:
        plain = tuple(word for word in piece if word != lang.OR)
        found, left = self._read(plain)
        if plain != piece:
            self.left += left
            if found or left or self.value is not None:
                self.value, self.doubt = self._joined(found), True
            return
        if self.corrects and (found or left):
            self.replaced, self.value, self.left = self.value, None, ()
            self.doubt = self.corrects = False
        elif found and self.value is None:  # "Not A" is settled once B is said.
            self.doubt = False
        self.left += left
        self.value = self._joined(found)

    def _joined(self, found: list[T]) -> T | None:
        value = self.value
        for one in found:
            both = one if value is None else self._join(value, one)
            self.doubt = self.doubt or both is None
            value = one if both is None else both
        return value
