"""When two Hungarian texts say the same. It compares words, not meanings."""

from unicodedata import normalize

from mikrobi.media.endpoint.hungarian import words

STEM = 4  # Letters that have to agree. Longer words may differ in their last two.


def folded(text: str) -> tuple[str, ...]:
    """Recognizers are not consistent about accents."""
    return words("".join(c for c in normalize("NFD", text) if not "\u0300" <= c <= "\u036f"))


LITTLE = frozenset(
    folded(
        "a az egy és is s de hogy meg el ez ezt azt van volt lesz ő én te mi ti ők már még csak "
        "aki ami ha mert vagy"
    )
)
NOT = frozenset(folded("nem ne sem se nincs nincsen sincs soha"))


def content(text: str) -> tuple[str, ...]:
    return tuple(word for word in folded(text) if word not in LITTLE and word not in NOT)


def denies(text: str) -> bool:
    return not NOT.isdisjoint(folded(text))


def says(text: str, statement: str) -> bool:
    """Every word of the statement that matters is in the text, maybe with another ending."""
    spoken, needed = folded(text), content(statement)
    stems = [word[: max(STEM, len(word) - 2)] for word in needed]
    return bool(stems) and all(any(word.startswith(stem) for word in spoken) for stem in stems)
