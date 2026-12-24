"""The fork's end-of-turn rules as a reference double. Source and MIT notice in kind.py.

Only the word lists are shared, they are unchanged. The phrase list is the fork's own.
"""

import re

from mikrobi.language.hu.endpoint import (
    FILLERS,
    GREETINGS,
    OPEN_VERBS,
    OPEN_WORDS,
    QUESTION_WORDS,
)
from mikrobi.language.hu.endpoint import PARTICLE_VERBS as MEG_IMPERATIVES
from mikrobi.media.endpoint.decide import Policy
from mikrobi.media.endpoint.kind import Kind

LEGACY_QUICK = frozenset(
    {
        "mondd újra", "ismételd meg", "igen", "nem", "jó", "oké", "köszönöm", "köszi",
        "hangosabban", "halkabban", "állj", "stop", "elég", "csend", "szia", "viszlát", "jó éjt",
        "mit látsz", "mikor jön a busz", "mikor jön a villamos",
    }
)  # fmt: skip
LEGACY = Policy(
    complete_ms=800,
    adaptive_max_ms=800,
    settle_ms=450,
    quick_tolerance_ms=150,
    quick_phrases=LEGACY_QUICK,
)


def legacy_classify(text: str, names: frozenset[str], quick: frozenset[str]) -> Kind:
    raw = text.strip()
    words = re.findall(r"\w+", raw.lower())
    if not words:
        return Kind.EMPTY
    phrase = " ".join(words)
    words = [next((n for n in names if len(w) >= 3 and n.startswith(w)), w) for w in words]
    last, before = words[-1], words[-2] if len(words) > 1 else ""
    if any(w in names for w in words) and all(w in names or w in GREETINGS for w in words):
        return Kind.VOCATIVE
    if raw.endswith((",", "...", "…", "-", "–", "—")):
        return Kind.INCOMPLETE
    if (len(words) <= 6 and raw.endswith(("?", "!"))) or phrase in quick:
        return Kind.QUICK
    if (
        last in OPEN_WORDS | FILLERS | OPEN_VERBS
        or re.fullmatch(r"[öő]+|hm+|m{2,}", last)
        or (last in QUESTION_WORDS and (not before or before in names))
        or (last == "meg" and before not in MEG_IMPERATIVES)
    ):
        return Kind.INCOMPLETE
    return Kind.COMPLETE
