"""When two texts say the same. It compares words, not meanings."""

from mikrobi.language import pack
from mikrobi.language.text import folded as folded

WHOLE = 4  # Words of at most so many letters have to agree as a whole: "to" is not in "tomorrow".


def content(text: str) -> tuple[str, ...]:
    return tuple(
        word
        for word in folded(text)
        if word not in pack.memory.LITTLE and word not in pack.memory.NOT
    )


def denies(text: str) -> bool:
    return not pack.memory.NOT.isdisjoint(folded(text))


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
