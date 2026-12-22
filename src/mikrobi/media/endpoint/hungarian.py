"""Hungarian end-of-turn text heuristics, ported from the ai-robot fork.

Source: main/xiaozhi-server/core/providers/asr/turn_end.py at
d1aba69bfca30668470611f6495ef3b90a7ada32. Modified for Mikrobi: closed list
of quick commands, "?" makes a clause complete instead of quick and "!" has no
effect, trailing question words stay open, names are ignored when judging the
rest, no regular expressions.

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


class Kind(StrEnum):
    EMPTY = "empty"
    VOCATIVE = "vocative"
    INCOMPLETE = "incomplete"
    QUICK = "quick"
    COMPLETE = "complete"


# Whole commands that take no complement. Common openers such as "igen", "nem", "jó" and
# "szia" and questions that a place or name can follow are left out on purpose.
QUICK_PHRASES = frozenset(
    {
        "mondd újra", "mondd még egyszer", "ismételd meg", "hangosabban", "halkabban",
        "beszélj hangosabban", "beszélj halkabban", "állj", "állj meg", "stop", "csend",
        "viszlát", "jó éjt", "most pihenj", "mit látsz", "hány óra van",
    }
)  # fmt: skip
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


def words(text: str) -> tuple[str, ...]:
    return tuple("".join(c if c.isalnum() else " " for c in text.lower()).split())


def _is_name(word: str, names: frozenset[str]) -> bool:
    """Partials cut names short, so three or more leading letters already count."""
    return word in names or (len(word) >= 3 and any(name.startswith(word) for name in names))


def _is_hesitation(word: str) -> bool:
    """ "ö", "őő", "hm", "hmm" and "mm", but no single consonant."""
    return not word.strip("öő") or (len(word) >= 2 and not word.removeprefix("h").strip("m"))


def _is_open(request: tuple[str, ...]) -> bool:
    last = request[-1]
    if request[-2:] == ("hogy", "vagy"):  # "how are you", not "or"
        return False
    if last in OPEN_WORDS or last in FILLERS or last in OPEN_VERBS or _is_hesitation(last):
        return True
    if last == "meg":
        return len(request) == 1 or request[-2] not in MEG_IMPERATIVES
    # "kapcsold ki" ends in a detached preverb, "hogy ki" in a question word.
    if last == "ki" and len(request) > 1 and request[-2] not in OPEN_WORDS:
        return False
    return last in QUESTION_WORDS  # "mondd meg, mikor" goes on.


def classify(
    text: str,
    names: Iterable[str] = DEFAULT_NAMES,
    quick_phrases: Iterable[str] = QUICK_PHRASES,
) -> Kind:
    """Judge the words so far. Text is NFC and names are single words."""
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
    if request in {words(phrase) for phrase in quick_phrases}:
        return Kind.QUICK
    # The recognizer's question mark tells "ez mi?" from an unfinished "mondd meg, mi".
    return Kind.INCOMPLETE if not raw.endswith("?") and _is_open(request) else Kind.COMPLETE
