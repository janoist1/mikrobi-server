"""Requests that need no model, ported from the ai-robot fork.

Source: main/xiaozhi-server/core/utils/exit_phrases.py at
d1aba69bfca30668470611f6495ef3b90a7ada32 (provenance record
dialogue-exit-rules). Modified for Mikrobi: word tuples instead of regular
expressions, all robot names of the endpoint rules, several farewells in a row
("jó éjszakát, szia"), a name with a call in front ("hé Robi, aludj"), and a
rule for a bare call.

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

from mikrobi.media.endpoint.hungarian import DEFAULT_NAMES, words

type Words = tuple[str, ...]


class Intent(StrEnum):
    CALL = "call"
    FAREWELL = "farewell"
    QUESTION = "question"


_ACCENTS = str.maketrans("áéíóöőúüű", "aeiooouuu")


def _folded(text: str) -> Words:
    """Recognizers are not consistent about accents. The text is NFC."""
    return words(text.lower().translate(_ACCENTS))


def _phrases(*texts: str) -> frozenset[Words]:
    return frozenset(_folded(text) for text in texts)


NAMES = _phrases(*DEFAULT_NAMES)
# "szia" and "csá" mean hello as well as bye. They open a conversation as a hello.
HELLO_OR_BYE = _phrases("szia", "csá")
# Not "kész": children say it in games.
FAREWELLS = HELLO_OR_BYE | _phrases(
    "ne figyelj", "ne figyelj tovább", "ne figyelj rám", "most ne figyelj",
    "aludj", "menj aludni", "pihenj", "pihenj le", "menj pihenni",
    "elég", "elég lesz", "ennyi", "ennyi volt", "befejeztük",
    "viszlát", "jó éjt", "jó éjszakát",
    "kapcsolj ki", "kapcsold ki magad", "hagyj békén", "ne zavarj",
    "lépj ki", "lépjél ki", "lépj ki figyelő üzemmódból", "lépjél ki figyelő üzemmódból",
)  # fmt: skip
_POLITE = NAMES | _phrases("kérlek", "légyszi", "akkor", "oké", "köszi", "kösz", "köszönöm")
# After the command "jó" and "na" change the meaning ("elég jó"), so they only lead.
_ADDRESSES = _phrases("hé", "hej", "figyelj", "figyi", "halló", "te")
_CALLS = NAMES | _ADDRESSES
_LEADS = (
    _POLITE
    | _phrases("na", "jó", "jól van", "rendben", "most már", "mondom hogy")
    | {pair for name in NAMES for call in _ADDRESSES for pair in (call + name, name + call)}
)


def _after(spoken: Words, start: int, phrases: Iterable[Words]) -> list[int]:
    """Every position that a run of phrases from `start` can reach."""
    reached = [start]
    for at in reached:
        ends = {at + len(phrase) for phrase in phrases if spoken[at : at + len(phrase)] == phrase}
        reached += sorted(ends.difference(reached))
    return reached


def _is_request(spoken: Words, commands: Iterable[Words]) -> bool:
    """One or more commands, with nothing around them but politeness."""
    more = _POLITE.union(commands)
    return any(
        spoken[start : start + len(command)] == command
        and len(spoken) in _after(spoken, start + len(command), more)
        for start in _after(spoken, 0, _LEADS)
        for command in commands
    )


def classify(text: str, *, first: bool) -> Intent:
    """Judge a final transcript. `first` means that nothing was asked before."""
    spoken = _folded(text)
    if "?" not in text and _is_request(spoken, FAREWELLS):
        if not (first and _is_request(spoken, HELLO_OR_BYE)):
            return Intent.FAREWELL
    if any((word,) in NAMES for word in spoken) and all((word,) in _CALLS for word in spoken):
        return Intent.CALL
    return Intent.QUESTION
