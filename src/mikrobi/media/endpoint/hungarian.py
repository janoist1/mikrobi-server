"""Hungarian end-of-turn text heuristics, ported from the ai-robot fork.

Source: main/xiaozhi-server/core/providers/asr/turn_end.py at
d1aba69bfca30668470611f6495ef3b90a7ada32. Modified for Mikrobi: a shorter
list of quick commands, "?" makes a short clause complete instead of quick and
"!" has no effect, trailing question words stay open, an address at the end is
ignored, a thing to remember stays open, no regular expressions.

MIT License

Copyright (c) 2025 xinnan-tech

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from collections.abc import Iterable
from enum import StrEnum
from itertools import pairwise
from unicodedata import normalize


class Kind(StrEnum):
    EMPTY = "empty"
    VOCATIVE = "vocative"
    INCOMPLETE = "incomplete"
    QUICK = "quick"
    COMPLETE = "complete"


# The fork's quick phrases that no request naturally continues. "állj", "halkabban" or "mondd
# újra" can go on after a pause ("... mert alszik a baba"), so they get the complete hold.
QUICK_PHRASES = frozenset({"stop", "csend", "viszlát", "jó éjt"})
DEFAULT_NAMES = frozenset({"robi", "mikrobi", "robika", "robot"})

# Words that cannot end a sentence: articles, conjunctions, relative pronouns, quantifiers.
OPEN_WORDS = frozenset(
    {
        "a", "az", "egy",
        "és", "s", "vagy", "hogy", "mert", "de", "ha", "mint", "hanem", "illetve", "sőt", "pedig",
        "majd", "ezért", "amikor", "ami", "amit", "amiről", "aki", "akit", "akinek", "ahol",
        "ahova", "ahonnan", "amelyik", "amíg", "valamint", "továbbá", "mégis", "bár",
        "nagyon", "olyan", "ilyen", "minden", "néhány", "pár", "sok", "kevés", "több", "legalább",
    }
)  # fmt: skip
FILLERS = frozenset({"izé", "szóval", "tehát", "például", "na", "nos", "hát"})
# Requests that need an object or a clause after them.
OPEN_VERBS = frozenset(
    {
        "szeretnék", "szeretném", "szeretnéd", "akarok", "akarom", "akarod", "tudnál", "tudnád",
        "tudod", "kérnék", "kérném", "mondd", "mondjad", "mutass", "keress", "kérdezd", "tegyél",
        "rakj", "játszd", "játssz", "kapcsold",
    }
)  # fmt: skip
QUESTION_WORDS = frozenset(
    {
        "mi", "mit", "mikor", "hol", "hová", "hova", "honnan", "hogyan", "miért", "ki", "kit",
        "kinek", "hány", "mennyi", "melyik", "milyen", "merre", "mire", "miről", "mivel",
    }
)  # fmt: skip
# "meg" ends a command after these verbs. After a noun it means "and".
MEG_IMPERATIVES = frozenset(
    {
        "ismételd", "ismételjed", "nézd", "nézz", "nézzed", "mutasd", "mutass", "mondd", "mondjad",
        "csináld", "csinálj", "keresd", "keress", "kérdezd", "kérdezz", "hallgasd", "hallgass",
        "várd", "várj", "állj", "állítsd", "próbáld", "jegyezd", "értsd", "számold", "old", "add",
        "írd", "rajzold", "nyisd", "fogd", "tanuld", "tanítsd", "mentsd", "vedd", "tedd",
        "magyarázd",
    }
)  # fmt: skip
GREETINGS = frozenset(
    {
        "szia", "szió", "helló", "hello", "hali", "halló", "hé", "hej", "figyelj", "figyi", "jó",
        "napot", "reggelt", "estét", "kedves", "te",
    }
)  # fmt: skip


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


# What every rule about a plain answer knows, without accents. Each feature adds its own words.
YES = frozenset(folded("igen ja aha ühüm jó oké ok rendben persze naná hogyne kérem jöhet mehet"))
NOT = frozenset(folded("ne nem se sem"))


def _is_name(word: str, names: frozenset[str]) -> bool:
    """Partials cut names short, so three or more leading letters already count."""
    return word in names or (len(word) >= 3 and any(name.startswith(word) for name in names))


def _is_hesitation(word: str) -> bool:
    """ "ö", "őő", "hm", "hmm" and "mm", but no single consonant."""
    return not word.strip("öő") or (len(word) >= 2 and not word.removeprefix("h").strip("m"))


def _is_open(request: tuple[str, ...], names: frozenset[str]) -> bool:
    last = request[-1]
    before = request[-2] if len(request) > 1 and not _is_name(request[-2], names) else ""
    if last in OPEN_WORDS or last in FILLERS or last in OPEN_VERBS or _is_hesitation(last):
        return True
    if last == "meg":
        return before not in MEG_IMPERATIVES
    if last == "ki":  # "kapcsold ki" ends in a detached preverb, "hogy ki" in a question word.
        return not before or before in OPEN_WORDS
    return last in QUESTION_WORDS  # "mondd meg, mikor" goes on.


def classify(
    text: str,
    names: Iterable[str] = DEFAULT_NAMES,
    quick_phrases: Iterable[str] = QUICK_PHRASES,
) -> Kind:
    """Judge the words so far. Names are single words.

    With the default lists no text gets a shorter hold than in the fork.
    """
    raw = text.strip()
    spoken = words(raw)
    if not spoken:
        return Kind.EMPTY
    known = frozenset(name.lower() for name in names)
    request = tuple(word for word in spoken if not _is_name(word, known))
    # Before punctuation: "Robi," is still only an address.
    if len(request) < len(spoken) and all(word in GREETINGS for word in request):
        return Kind.VOCATIVE
    # The recognizer ends a segment this way when the speaker trailed off.
    if raw.endswith((",", "...", "…", "-", "–", "—")):
        return Kind.INCOMPLETE
    if spoken in {words(phrase) for phrase in quick_phrases}:
        return Kind.QUICK
    # The recognizer's question mark tells "ez mi?" from an unfinished "mondd meg, mi".
    if raw.endswith("?") and len(spoken) <= 6:
        return Kind.COMPLETE
    if any(pair == ("jegyezd", "meg") for pair in pairwise(spoken)):
        return Kind.INCOMPLETE  # People think in the middle: "..., hogy a kutyám neve ... Bodri".
    while _is_name(spoken[-1], known):  # "rajzolj egy, Robi" is as open as "rajzolj egy".
        spoken = spoken[:-1]
    return Kind.INCOMPLETE if _is_open(spoken, known) else Kind.COMPLETE
