"""How long a silence ends the turn. Every number of it is in this file (SV-083).

Silence after the last word in ms, before the turn ends, old -> new:

    words so far                      talk         yes/no       quiz         riddle       together
    a sentence                        960          960          960 -> 1800  960 -> 2500  960 -> 2000
    "yes"                             960          960 -> 800   960 -> 1800  960 -> 2500  960 -> 2000
    "no"                              960          960 -> 1200  960 -> 1800  960 -> 2500  960 -> 2000
    it cannot end here ("and")        1800         1800         1800         1800 -> 2500 1800 -> 2000
    only a name                       2000         2000         2000         2000 -> 2500 2000
    a voice, but no words yet         1200         1200         1200 -> 1800 1200 -> 2500 1200 -> 2000
    "wait", "I am thinking", "er"     960 or 1800 -> 4500, everywhere
    "I do not know", "help"           as a sentence in talk; 960 -> 600 in a quiz or riddle
    "stop it"                         960          960          960 -> 600   960 -> 600   960 -> 600
    the right answer                  -            -            960 -> 600   960 -> 600   -
    "yes" to an offer in a game       -            -            960 -> 800   960 -> 800   -
    a whole move, "louder"            960          960          960          960          960
    "stop", "silence", "bye"          450, everywhere, as before
    nothing at all since the start    8 s          8 s          8 -> 15 s    8 -> 15 s    8 -> 15 s

"yes/no": the robot has just asked a question for a yes or a no. "together": a game of pretend, or
a tale that the robot ended with a question. "talk": everything else, also whenever nobody knows.
A sentence in talk, yes/no, or a whole move gets up to 1300 if its speaker has paused before.

Measured with simulated pauses: tests/sv_083/test_pauses.py, results in docs/HOLDS.md.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from mikrobi.language import pack
from mikrobi.media.endpoint.kind import Kind


class Situation(StrEnum):
    TALK = "talk"
    YES_NO = "yes_no"
    QUIZ = "quiz"
    RIDDLE = "riddle"
    """Also guessing, sums and a move in a game."""
    TOGETHER = "together"


@dataclass(frozen=True, slots=True)
class Row:
    sentence_ms: int | None
    """After a sentence that could be over. None: complete_ms of the Policy."""
    first_word_ms: int
    """Without any voice from the start of the upload on."""


ROWS = {
    Situation.TALK: Row(None, 8_000),
    Situation.YES_NO: Row(None, 8_000),
    Situation.QUIZ: Row(1800, 15_000),
    Situation.RIDDLE: Row(2500, 15_000),
    Situation.TOGETHER: Row(2000, 15_000),
}


@dataclass(frozen=True, slots=True)
class Policy:
    """Holds in milliseconds of silence after the last speech, by what was said.

    quick_ms, sure_ms and yes_ms are for words that nothing follows. Every other hold outlasts a
    900 ms hesitation, also when the VAD misses almost 30 ms of speech at both of its edges.
    settle_ms exceeds the 700 ms of queued audio that can arrive in one burst, before the
    recognizer had time to answer. The three short holds need text that reaches the speech end
    within quick_tolerance_ms, one VAD window, so that no short word is still
    unheard. Sweep quick_ms and quick_phrases for short commands.
    stale_ms ends the wait for a recognizer that does not settle, but never sooner than fresh_ms
    after the hold itself, or a long hold would end before a late word had its time.
    """

    quick_ms: int = 450
    complete_ms: int = 960
    incomplete_ms: int = 1800
    vocative_ms: int = 2000
    empty_ms: int = 1200
    sure_ms: int = 600
    yes_ms: int = 800
    no_ms: int = 1200
    move_ms: int = 960
    thinking_ms: int = 4500
    adaptive_max_ms: int = 1300
    adaptive_margin_ms: int = 150
    tolerance_ms: int = 150
    quick_tolerance_ms: int = 32
    settle_ms: int = 720
    stale_ms: int = 2500
    fresh_ms: int = 500
    capture_ms: int = 30_000
    names: frozenset[str] = pack.words.ROBOT_NAMES
    quick_phrases: frozenset[str] = pack.endpoint.QUICK_PHRASES

    def __post_init__(self) -> None:
        holds = [self.hold_ms(kind) for kind in Kind if kind is not Kind.THINKING]
        margins = (
            self.adaptive_margin_ms,
            self.tolerance_ms,
            self.settle_ms,
            self.thinking_ms,
            self.fresh_ms,
        )
        if (
            any(type(ms) is not int or ms <= 0 for ms in (*holds, *margins))
            or type(self.quick_tolerance_ms) is not int
            or not 0 <= self.quick_tolerance_ms <= self.tolerance_ms
            or not self.quick_ms <= self.complete_ms <= self.incomplete_ms
            or not self.complete_ms <= self.adaptive_max_ms
            or not max(*holds, self.adaptive_max_ms) <= self.stale_ms < self.capture_ms
            or not self.incomplete_ms <= self.thinking_ms < self.capture_ms - self.fresh_ms
        ):
            raise ValueError("invalid endpoint policy")

    def hold_ms(self, kind: Kind, situation: Situation = Situation.TALK) -> int:
        """The table above."""
        sentence = ROWS[situation].sentence_ms or self.complete_ms
        return {
            Kind.QUICK: self.quick_ms,
            Kind.SURE: self.sure_ms,
            Kind.YES: self.yes_ms,
            Kind.NO: self.no_ms,
            Kind.MOVE: self.move_ms,
            Kind.THINKING: self.thinking_ms,
            Kind.COMPLETE: sentence,
            Kind.INCOMPLETE: max(self.incomplete_ms, sentence),
            Kind.VOCATIVE: max(self.vocative_ms, sentence),
            Kind.EMPTY: max(self.empty_ms, sentence),
        }[kind]


DEFAULT_POLICY = Policy()


def _nothing(text: str) -> Kind | None:
    return None


@dataclass(frozen=True, slots=True, repr=False)
class Moment:
    """What the talk knows when an upload begins. The endpointer asks no more about it."""

    situation: Situation = Situation.TALK
    meaning: Callable[[str], Kind | None] = _nothing
    """Judges all words so far where they mean more than their grammar tells, or None. It can
    shorten only what could be the end of a sentence. THINKING always counts."""

    @property
    def first_word_ms(self) -> int:
        return ROWS[self.situation].first_word_ms
