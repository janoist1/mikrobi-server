"""The place on a board of three by three that a child names. The package tells the source."""

from mikrobi.language import pack
from mikrobi.language.text import Words
from mikrobi.play.speech import Said, settle

lang = pack.play

type Marks = frozenset[str]
"""What was said of the place, as `places` of the language gives it."""

_ROWS = {"top": 0, "bottom": 2}
_COLUMNS = {"left": 0, "right": 2}
_CORNERS = frozenset({0, 2, 6, 8})
_ONLY_NOUNS = frozenset({"row", "column"})


def _read(words: Words) -> tuple[list[Marks], Words]:
    marks, left = lang.places(words)
    return [marks] if marks else [], left


def _both(one: Marks, other: Marks) -> Marks:
    return one | other


def said(text: str) -> Said[Marks]:
    return settle(text, _read, _both)


def _middle(marks: Marks) -> set[int]:
    row, column = marks & _ROWS.keys(), marks & _COLUMNS.keys()
    if row and column:
        return set()
    if row or "column" in marks:
        return {1, 4, 7}
    if column or "row" in marks:
        return {3, 4, 5}
    return {4}


def _index(cell: str) -> int:
    return "abc".index(cell[0]) + 3 * (int(cell[1]) - 1)


def fitting(marks: Marks) -> tuple[int, ...]:
    """The cells that it can mean. A contradiction fits none, two cells by name are two."""
    named = {_index(mark) for mark in marks if mark[-1].isdigit()}
    if len(named) > 1:
        return tuple(sorted(named))
    found = named or set(range(9))
    for mark in marks:
        if mark in _ROWS:
            found &= {i for i in range(9) if i // 3 == _ROWS[mark]}
        elif mark in _COLUMNS:
            found &= {i for i in range(9) if i % 3 == _COLUMNS[mark]}
        elif mark == "corner":
            found &= _CORNERS
        elif mark == "middle":
            found &= _middle(marks)
    return tuple(sorted(found))


def meant(place: Said[Marks]) -> tuple[int, ...] | None:
    """See cells(). It does not look at the words beside the place."""
    marks = place.value or frozenset()
    if marks <= _ONLY_NOUNS:
        return () if place.doubt else None
    found = fitting(marks)
    return () if place.doubt and len(found) == 1 else found


def cells(text: str) -> tuple[int, ...] | None:
    """One cell from 0 to 8. Several, or none at all, if that is not clear. None if the words
    are about something else."""
    place = said(text)
    return None if place.left else meant(place)
