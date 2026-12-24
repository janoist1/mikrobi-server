"""When two Hungarian texts say the same. It compares words, not meanings."""

from unicodedata import normalize

from mikrobi.media.endpoint.hungarian import words

WHOLE = 4  # Words of at most so many letters have to agree as a whole: "hol" is not in "holnap".


def folded(text: str) -> tuple[str, ...]:
    """Recognizers are not consistent about accents."""
    return words("".join(c for c in normalize("NFD", text) if not "\u0300" <= c <= "\u036f"))


LITTLE = frozenset(
    folded(
        "a az egy és is s de hogy meg el ez ezt azt van volt lesz ő én te mi ti ők már még csak "
        "aki ami ha mert vagy itt ott vagyok vagyunk voltam voltál voltunk jó jól nagyon hol hova "
        "honnan mit ki kit miért mikor hogyan milyen amit valami valamit bármi bármit akármit "
        "semmit engem nekem neked tőled tőlem mondtam mondtad mondta mondd kérdeztem kérdezek "
        "kérdezhetek kértem kérek kérem kérte egyszer kis most egészet mindent robot robi mikrobi"
    )
)
NOT = frozenset(folded("nem ne sem se nincs nincsen sincs soha"))


def content(text: str) -> tuple[str, ...]:
    return tuple(word for word in folded(text) if word not in LITTLE and word not in NOT)


def denies(text: str) -> bool:
    return not NOT.isdisjoint(folded(text))


def states(text: str) -> bool:
    """One word alone, such as a name, is in too much that was said."""
    return len(content(text)) > 1


def says(text: str, statement: str) -> bool:
    """Every word of the statement that matters is in the text, a long one in any form."""
    return covers(folded(text), content(statement))


def covers(spoken: tuple[str, ...], needed: tuple[str, ...]) -> bool:
    return bool(needed) and all(_has(spoken, word) for word in needed)


def _has(spoken: tuple[str, ...], word: str) -> bool:
    if len(word) <= WHOLE:
        return word in spoken
    stem = word[: max(WHOLE, len(word) - 2)]
    return any(said.startswith(stem) for said in spoken)


def sentences(text: str) -> list[str]:
    for mark in "!?…\n":
        text = text.replace(mark, ".")
    return [part for part in text.split(".") if part.strip()]
