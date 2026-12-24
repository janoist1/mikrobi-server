"""What children say in a game: places, cards, numbers, answers and their endings.

Without accents, if nothing else is said. No rule of a game. mikrobi/play/__init__.py has the
source and the notice.
"""

from mikrobi.language.hu import words
from mikrobi.language.text import Words, folded, phrases


def _set(text: str) -> frozenset[str]:
    return frozenset(folded(text))


def fold(word: str) -> str:
    return "".join(folded(word))


# --- A sentence -------------------------------------------------------------------------------

WELL = "hát"
"""With its accent. Without it, it is the number six."""
OR = "vagy"
THAT = "hogy"
NOT = words.NOT | _set("mégse mégsem dehogy dehogyis")
# What comes after one of these replaces what was said before.
CORRECTIONS = _set(
    "várj várjál inkább mégis hanem jaj vagyis azaz mármint pontosabban bocs bocsi bocsánat "
    "tévedtem eltévedtem elrontottam"
)
REASONS = _set("mert ugyanis hiszen")
TAGS = phrases("nem", "nem igaz", "nem jó")
"""At the end of a question they ask for a yes and deny nothing: "A vidra, nem?"."""

_SMALL = words.ROBOT_NAMES | _set(
    "a az egy ez azt ezt én te hogy akkor most na jó oké ok ó ő hű hú hm hmm izé nos hé ugye igaz "
    "talán szerintem legyen lesz lehet kérem kérek kérlek légyszi légyszíves köszi tehát szóval "
    "mondjuk tudom igen"
)

DIGIT_ENDINGS = _set("t at et ot öt ra re ba be ban ben on en ön n")
"""As they stand after a hyphen: "a B2-re", "3-at"."""

# --- A place on a board of three by three -----------------------------------------------------

_COLUMNS = {
    "sze": "c", "sz": "c", "ce": "c", "c": "c", "pe": "b", "p": "b", "be": "b", "b": "b", "a": "a",
}  # fmt: skip
"""Also as misheard. The longest first."""
_ROWS = {
    "1": "1", "egy": "1", "egyes": "1", "2": "2", "ketto": "2", "kettes": "2",
    "3": "3", "harom": "3", "harmas": "3",
}  # fmt: skip
_ROW_NOUNS = ("egyes", "kettes", "harmas")
_PLACE_ENDINGS = ("", "ra", "re", "ba", "be", "ban", "ben", "on", "en", "n", "at", "et", "ot", "t")
_PUT = _set("tedd tegyed tegyél teszem teszek tenném tennék rakd rakjad rakom rakok raknám")
_SIDES = {
    "bal": "left", "baloldal": "left", "jobb": "right", "jobboldal": "right",
    **dict.fromkeys(folded("fent fenn felső felül fel legfelül legfelső"), "top"),
    **dict.fromkeys(folded("lent lenn alsó alul le legalul legalsó"), "bottom"),
}  # fmt: skip
_FROM_MIDDLE = {"fole": "top", "folott": "top", "ala": "bottom", "alatt": "bottom"}
_PARTS = {"sor": "row", "oszlop": "column", "sarok": "corner", "sarka": "corner"}
_LONE = _set("jobb fel le")
"""Without a move or a noun they mean "better", "up you go" and the like."""
_AT_A_PLACE = _PUT | _set(
    "mező mezőt mezőre mezőbe oldal oldalra oldalon oldalt szél széle szélére szélen szélre "
    "rész részre részbe hely helyre kocka kockába kockára négyzet négyzetbe"
)
_PLACE_FILLERS = (
    _SMALL
    | _AT_A_PLACE
    | _set("iksz ikszet ikszem x oda ide ott lépek megyek jöhet jöjjön választom és")
)


def _with_ending(word: str, table: dict[str, str]) -> str | None:
    stems = (word.removesuffix(ending) for ending in _PLACE_ENDINGS if word.endswith(ending))
    return next((table[stem] for stem in stems if stem in table), None)


def _cell(said: Words, at: int) -> tuple[str, int] | None:
    """The cell that begins here, as "b3", and how many words it takes."""
    word = said[at]
    for start, column in _COLUMNS.items():
        rest = word[len(start) :] if word.startswith(start) else ""
        if rest and (column != "a" or rest[0].isdigit()) and (row := _with_ending(rest, _ROWS)):
            return column + row, 1
    if word not in _COLUMNS or at + 1 == len(said):
        return None
    if word == "be" and at and said[at - 1] in _PUT:  # "Tedd be egy sarokba!"
        return None
    if word == "a" and said[at + 1].startswith(_ROW_NOUNS):  # "a kettes" is no A2.
        return None
    row = _with_ending(said[at + 1], _ROWS)
    return (_COLUMNS[word] + row, 2) if row else None


def places(said: Words) -> tuple[frozenset[str], Words]:
    """What the words tell of a place, and the words that have nothing to do with one.

    A cell from "a1" to "c3", or left, right, top, bottom, middle, row, column and corner.
    """
    said = tuple(fold(word) for word in said)
    marks: set[str] = set()
    lone: set[str] = set()
    left: Words = ()
    at = 0
    while at < len(said):
        word, before = said[at], said[at - 1] if at else ""
        cell = _cell(said, at)
        at += cell[1] if cell else 1
        if cell:
            marks.add(cell[0])
        elif word in ("fel", "le", "be") and before in _PUT:
            continue
        elif word.startswith("kozep"):
            marks.add("middle")
        elif word in _FROM_MIDDLE and before.startswith("kozep"):
            marks.add(_FROM_MIDDLE[word])
        elif mark := _with_ending(word, _SIDES) or _with_ending(word, _PARTS):
            marks.add(mark)
            lone |= {word} & _LONE
        elif word not in _PLACE_FILLERS:
            left += (word,)
    if len(marks) == len(lone) == 1 and _AT_A_PLACE.isdisjoint(said):
        return frozenset(), (*left, *lone)
    return frozenset(marks), left
