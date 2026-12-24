"""A question with a known answer, and clues that come one after the other.

A guessed word begins with one clue given, a riddle with none, and a quiz has none at all.
"""

from dataclasses import dataclass

from mikrobi.language import pack
from mikrobi.language.request import is_request
from mikrobi.language.text import folded, words
from mikrobi.play.answer import Answer, Verdict, begins, check
from mikrobi.play.mode import Ask, Note, Outcome, View, Waiting
from mikrobi.play.speech import finished

lang = pack.play


@dataclass(frozen=True, slots=True, kw_only=True)
class Judged(Outcome):
    right: bool
    clue: int | None = None
    """The clue that a miss has brought, from 0. After the last one a miss ends the game."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Clue(Outcome):
    """Somebody asked for it."""

    clue: int | None
    """None if all of them were given."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GivenUp(Outcome):
    pass


@dataclass(frozen=True, slots=True, kw_only=True)
class Clues:
    answer: Answer
    clues: tuple[str, ...] = ()
    given: int = 0
    """How many of the clues the child has."""
    kind: Waiting = Waiting.RIDDLE
    over: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.given <= len(self.clues):
            raise ValueError("there are not so many clues")

    @property
    def view(self) -> View:
        """The clues given, and the answer once it is over."""
        solved = ((self.answer.right[0],),) if self.over else ()
        return tuple((clue,) for clue in self.clues[: self.given]) + solved

    @property
    def waits(self) -> Waiting | None:
        return None if self.over else self.kind

    def heard(self, text: str) -> tuple["Clues", Outcome | Note | None]:
        """After a note to judge, judged() takes the model's word."""
        if self.over:
            return self, None
        verdict = check(text, self.answer)
        if verdict in (Verdict.RIGHT, Verdict.WRONG):
            return self.judged(verdict is Verdict.RIGHT)
        said = folded(text)
        if is_request(said, lang.GIVES_UP):
            return self.give_up()
        if is_request(said, lang.WANTS_CLUE):
            return self.next_clue()
        return self, None if verdict is None else Note(Ask.JUDGE)

    def complete(self, text: str) -> bool:
        """A wrong number may still grow, as thirty into thirty-five."""
        grows = any(lang.number(word) is not None for word in words(text)[-1:])
        return self._known(text) and finished(text) and (not grows or self.right(text))

    def right(self, text: str) -> bool:
        return not self.over and check(text, self.answer) is Verdict.RIGHT

    def keeps(self, text: str) -> bool:
        return self._known(text) or (not self.over and begins(text, self.answer))

    def _known(self, text: str) -> bool:
        return not self.over and check(text, self.answer) in (Verdict.RIGHT, Verdict.WRONG)

    def judged(self, right: bool) -> tuple["Clues", Judged]:
        """After a guess that the check or the model has judged."""
        if right or self.given == len(self.clues):
            return self._with(self.given, over=True), Judged(right=right, over=True)
        return self._with(self.given + 1), Judged(right=False, clue=self.given)

    def next_clue(self) -> tuple["Clues", Clue]:
        if self.given == len(self.clues):
            return self._with(self.given), Clue(clue=None)
        return self._with(self.given + 1), Clue(clue=self.given)

    def give_up(self) -> tuple["Clues", GivenUp]:
        return self._with(self.given, over=True), GivenUp(over=True)

    def _with(self, given: int, *, over: bool = False) -> "Clues":
        if self.over:
            raise ValueError("the game is over")
        return Clues(answer=self.answer, clues=self.clues, given=given, kind=self.kind, over=over)
