"""The article, the endings of nouns, and the words that open a reason."""

_VOWELS = "aáeéiíoóöőuúüű"
_FRONT = frozenset("eéiíöőüű")

ENDINGS = frozenset(
    " t et at ot ba be ban ben bol ra re on en n rol nal nel tol hoz hez val vel nak nek ig ert k ek "
    "ak ok ket kat m em am om met mat emet amat omat d det dat ja je jat jet nk nkat nket".split(
        " "
    )
)
"""What is added to a noun, without accents, or nothing: "lámpát", "lámpában", "lámpám"."""

BECAUSE = "mert"
SO_THAT_NOT = ("hogy", "ne")


def article(word: str) -> str:
    return "az" if word[:1].lower() in _VOWELS else "a"


def accusative(name: str) -> str:
    """Of the last word: "kis lámpa" becomes "kis lámpát"."""
    head, _, word = name.rpartition(" ")
    low = word.lower()
    if low[-1] == "a":
        word = word[:-1] + "át"
    elif low[-1] == "e":
        word = word[:-1] + "ét"
    elif low[-1] in _VOWELS or low.endswith(("s", "z", "n", "ny", "l", "ly", "r", "j")):
        word += "t"
    else:
        last = next((letter for letter in reversed(low) if letter in _VOWELS), "a")
        word += ("öt" if last in "öőüű" else "et") if last in _FRONT else "ot"
    return f"{head} {word}" if head else word
