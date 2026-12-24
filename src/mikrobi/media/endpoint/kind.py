"""End-of-turn text heuristics, ported from the ai-robot fork.

Source: main/xiaozhi-server/core/providers/asr/turn_end.py at
d1aba69bfca30668470611f6495ef3b90a7ada32. Modified for Mikrobi: a shorter
list of quick commands, "?" makes a short clause complete instead of quick and
"!" has no effect, trailing question words stay open, an address at the end is
ignored, a thing to remember stays open, no regular expressions. The words and
the grammar of the language are in its pack.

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

from mikrobi.language import pack
from mikrobi.language.text import words


class Kind(StrEnum):
    EMPTY = "empty"
    VOCATIVE = "vocative"
    INCOMPLETE = "incomplete"
    QUICK = "quick"
    COMPLETE = "complete"
    # Only a Moment (policy.py) gives these.
    SURE = "sure"
    YES = "yes"
    NO = "no"
    MOVE = "move"
    THINKING = "thinking"


def _is_name(word: str, names: frozenset[str]) -> bool:
    """Partials cut names short, so three or more leading letters already count."""
    return word in names or (len(word) >= 3 and any(name.startswith(word) for name in names))


def _is_open(request: tuple[str, ...], names: frozenset[str]) -> bool:
    before = request[-2] if len(request) > 1 and not _is_name(request[-2], names) else ""
    return pack.endpoint.leaves_open(request[-1], before)


def classify(
    text: str,
    names: Iterable[str] = pack.words.ROBOT_NAMES,
    quick_phrases: Iterable[str] = pack.endpoint.QUICK_PHRASES,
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
    # Before punctuation: a name with a comma is still only an address.
    if len(request) < len(spoken) and all(word in pack.endpoint.GREETINGS for word in request):
        return Kind.VOCATIVE
    # The recognizer ends a segment this way when the speaker trailed off.
    if raw.endswith((",", "...", "…", "-", "–", "—")):
        return Kind.INCOMPLETE
    if spoken in {words(phrase) for phrase in quick_phrases}:
        return Kind.QUICK
    # The recognizer's question mark tells a short question from a sentence that stops at "what".
    if raw.endswith("?") and len(spoken) <= 6:
        return Kind.COMPLETE
    if f" {pack.endpoint.REMEMBER} " in f" {' '.join(spoken)} ":
        return Kind.INCOMPLETE
    while _is_name(spoken[-1], known):  # A name after an open sentence does not close it.
        spoken = spoken[:-1]
    return Kind.INCOMPLETE if _is_open(spoken, known) else Kind.COMPLETE
