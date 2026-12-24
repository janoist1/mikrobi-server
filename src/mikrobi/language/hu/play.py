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

# --- Endings ----------------------------------------------------------------------------------

_VOWELS = "aáeéiíoóöőuúüű"
_CASES = (
    "ra re ról ről tól től ba be ban ben ból ből nak nek hoz hez höz nál nél ért ig ként".split()
)
_AFTER_VOWEL = frozenset([*_CASES, "t", "n", "val", "vel"])
_AFTER_CONSONANT = frozenset([*_CASES, *"at et ot öt on en ön".split()])
_MANY = frozenset(["", *_CASES, *"at et on en ön kal kel".split()])
DIGIT_ENDINGS = _set("t at et ot öt ra re ba be ban ben on en ön n")
"""As they stand after a hyphen: "a B2-re", "3-at"."""


def _sound(word: str) -> str:
    return word.replace("ly", "j")


def _stems(name: str) -> list[tuple[str, bool]]:
    """The forms that take an ending, and whether only one that begins with a vowel."""
    stems = [(name[:-1] + {"a": "á", "e": "é"}.get(name[-1], name[-1]), False)]
    if len(name) >= 4 and name[-1] not in _VOWELS:
        if name[-2] in "oeö" and name[-3] not in _VOWELS:  # "bokor", "bokrot"
            stems.append((name[:-2] + name[-1], True))
        if name[-2] in "áé":  # "pohár", "poharat"
            stems.append((name[:-2] + {"á": "a", "é": "e"}[name[-2]] + name[-1], True))
    return stems


def _ends(ending: str, stem: str, short: bool) -> bool:
    last = stem[-1]
    if last in _VOWELS:
        return ending in _AFTER_VOWEL or (ending[:1] == "k" and ending[1:] in _MANY)
    if ending in _AFTER_CONSONANT or ending in (last + "al", last + "el"):
        return True
    if short:  # "várok" (I wait) and "halt" (died) are no forms of "vár" and "hal".
        return False
    return ending == "t" or (ending[:2] in ("ak", "ek", "ok", "ök") and ending[2:] in _MANY)


def is_form(word: str, name: str) -> bool:
    """Whether `word` is `name`, perhaps with an ending. Both in small letters with accents.

    Accents tell "babot" (bean) from "bábot" (puppet). A word without any may come from a
    recognizer that left them out.
    """
    word, name = _sound(word), _sound(name)
    if word == name or (word.isascii() and word == fold(name)):
        return True
    if len(name) < 3 or not name.isalpha():
        return False
    unmarked = word.isascii() and len(name) >= 4
    for stem, before_vowel in _stems(name):
        for start in (stem, fold(stem)) if unmarked else (stem,):
            ending = word[len(start) :] if word.startswith(start) else ""
            if not ending or (before_vowel and ending[0] not in _VOWELS):
                continue
            if _ends(ending, start, len(name) < 4):
                return True
    return False


# --- Numbers ----------------------------------------------------------------------------------

_ONES = {
    "egy": 1, "ket": 2, "ketto": 2, "kett": 2, "harom": 3, "harm": 3, "negy": 4, "ot": 5,
    "hat": 6, "het": 7, "nyolc": 8, "nyoc": 8, "kilenc": 9,
}  # fmt: skip
_TENS = {
    "tizen": 10, "huszon": 20, "harminc": 30, "negyven": 40, "otven": 50, "hatvan": 60,
    "hetven": 70, "nyolcvan": 80, "kilencven": 90,
}  # fmt: skip
_WHOLE = {**_ONES, **_TENS, "nulla": 0, "tiz": 10, "husz": 20}
_FIRST_HALVES = ("tizen", "huszon")
_NUMBER_ENDINGS = ("", "t", "at", "et", "ot", "n", "an", "en", "on", "ra", "re")
ONE = "egy"
"""It is the article, too."""


def _value(word: str) -> int | None:
    if word in _WHOLE:
        return _WHOLE[word]
    for name, size in (("ezer", 1000), ("szaz", 100)):
        before, found, after = word.partition(name)
        if found:
            many = _value(before) if before else 1
            rest = _value(after) if after else 0
            return None if many is None or rest is None else many * size + rest
    for name, ten in _TENS.items():
        one = _ONES.get(word.removeprefix(name)) if word.startswith(name) else None
        if one is not None:
            return ten + one
    return None


def number(word: str) -> int | None:
    """ "8", "nyolc", "nyolcat", "huszonötöt". Not "ott" (there) and not "egyen" (eat).

    A number that ends with "tizen" or "huszon" was cut off.
    """
    if word.isascii() and word.isdigit():
        return int(word) if len(word) <= 9 else None
    word = fold(word)
    if word in ("ott", "egyen", "egyre", "egyetlen") or word.endswith(_FIRST_HALVES):
        return None
    stems = [word.removesuffix(ending) for ending in _NUMBER_ENDINGS if word.endswith(ending)]
    return next((value for stem in stems if (value := _value(stem)) is not None), None)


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


# --- An answer --------------------------------------------------------------------------------

ARTICLES = _set("a az egy")
ANSWER_FILLERS = _SMALL | _set(
    "biztos biztosan válasz válaszom megfejtés megoldás tipp tippem tippelek gondolom gondolok gondoltam választom "
    "hiszem csak könnyű egyszerű nehéz megvan e hihi hehe haha jé jee hurrá arra mondom ja aha "
    "persze"
)
TALK = _set(
    "mi mit mikor hol hová hova honnan hogyan miért ki kit kinek hány mennyi melyik milyen merre "
    "miről mivel mondd mondjad mutasd mutass keress kapcsold kapcsolj játsszunk rajzolj mesélj "
    "szeretnék akarok akarom tudsz tudnál"
)
"""A sentence with one of these asks or wants something. It is no answer."""
GIVES_UP = phrases("feladom", "feladjuk", "én feladom", "ezt feladom", "nem tudom feladom")
WANTS_CLUE = phrases(
    "segíts", "segítség", "segítséget", "segítséget kérek", "kérek segítséget", "súgj", "súgjál",
    "adj egy tippet", "kérek egy tippet", "kérek még egy tippet", "kérek egy segítséget",
    "még egy tippet", "adj még egy tippet", "tippet kérek",
)  # fmt: skip


# --- Cards ------------------------------------------------------------------------------------

_CARD_NAMES = {
    name: number
    for number, names in enumerate(
        (
            "egyes első", "kettes második", "hármas harmadik", "négyes negyedik", "ötös ötödik",
            "hatos hatodik", "hetes hetedik", "nyolcas nyolcadik", "kilences kilencedik",
            "tízes tizedik", "tizenegyes tizenegyedik", "tizenkettes tizenkettedik",
        ),
        1,
    )
    for name in folded(names)
}  # fmt: skip
MOST_CARDS = 12
"""No name for a further one."""
_CARD = ("kartya", "lap", "par", "kep")
_CARD_FILLERS = _SMALL | _set(
    "és meg aztán utána majd kártya kártyát kártyákat lap lapot lapokat számú as es os ös est ast "
    "fordítsd fordítom fordítsuk fordíts fel nézzük mutasd nyisd legyenek is jöhet jöjjön választom"
)


def _card(word: str) -> int | None:
    stems = (word.removesuffix(end) for end in ("", "at", "et", "t") if word.endswith(end))
    named = next((_CARD_NAMES[stem] for stem in stems if stem in _CARD_NAMES), None)
    return number(word) if named is None else named


def cards(said: Words, count: int) -> tuple[list[int], Words]:
    """The numbers of cards from 1, and the words that have nothing to do with one."""
    said = tuple(fold(word) for word in said)
    found: list[int] = []
    left: Words = ()
    for at, word in enumerate(said):
        value = _card(word)
        if word == ONE and "".join(said[at + 1 : at + 2]).startswith(_CARD):  # "a card"
            continue
        if word == "egyet" and said[at - 1 : at] == ("fel",):  # "turn one up"
            left += (word,)
        elif value is None:
            left += () if word in _CARD_FILLERS else (word,)
        elif value > count and value < 100 and all(1 <= n <= count for n in divmod(value, 10)):
            found += divmod(value, 10)  # Two cards are often written as one number.
        else:
            found.append(value)
    return found, left
