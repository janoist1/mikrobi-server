"""Requests that need no model, ported from the ai-robot fork.

Source: main/xiaozhi-server/core/utils/exit_phrases.py at
d1aba69bfca30668470611f6495ef3b90a7ada32 (provenance record
dialogue-exit-rules). Modified for Mikrobi: word tuples instead of regular
expressions, all robot names of the endpoint rules, several farewells in a row
("jó éjszakát, szia"), a name with a call in front ("hé Robi, aludj"), a rule
for a bare call, and stops that are no farewell.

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

from enum import StrEnum

from mikrobi.dialogue.phrases import ADDRESSES, NAMES, folded, is_request, phrases


class Intent(StrEnum):
    CALL = "call"
    FAREWELL = "farewell"
    STOP = "stop"
    QUESTION = "question"


# "szia" and "csá" mean hello as well as bye. They open a conversation as a hello.
HELLO_OR_BYE = phrases("szia", "csá")
# Not "kész": children say it in games.
FAREWELLS = HELLO_OR_BYE | phrases(
    "ne figyelj", "ne figyelj tovább", "ne figyelj rám", "most ne figyelj",
    "aludj", "menj aludni", "pihenj", "pihenj le", "menj pihenni",
    "elég", "elég lesz", "ennyi", "ennyi volt", "befejeztük",
    "viszlát", "jó éjt", "jó éjszakát",
    "kapcsolj ki", "kapcsold ki magad", "hagyj békén", "ne zavarj",
    "lépj ki", "lépjél ki", "lépj ki figyelő üzemmódból", "lépjél ki figyelő üzemmódból",
)  # fmt: skip
# They end the listening, but no conversation: a policeman says them in a game of pretend.
STOPS = phrases("csend", "stop", "állj", "hagyd abba", "elég volt")
_CALLS = NAMES | ADDRESSES


def classify(text: str, *, first: bool) -> Intent:
    """Judge a final transcript. `first` means that nothing was asked before."""
    spoken = folded(text)
    if "?" not in text and is_request(spoken, STOPS):
        return Intent.STOP
    if "?" not in text and is_request(spoken, FAREWELLS | STOPS):
        if not (first and is_request(spoken, HELLO_OR_BYE)):
            return Intent.FAREWELL
    if any((word,) in NAMES for word in spoken) and all((word,) in _CALLS for word in spoken):
        return Intent.CALL
    return Intent.QUESTION
