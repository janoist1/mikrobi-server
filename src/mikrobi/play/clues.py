"""A question with a known answer, and clues that come one after the other.

A guessed word begins with one clue given, a riddle with none, and a quiz has none at all.
"""

from dataclasses import dataclass

from mikrobi.play.answer import Answer
from mikrobi.play.mode import Outcome, View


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
    over: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.given <= len(self.clues):
            raise ValueError("there are not so many clues")

    @property
    def view(self) -> View:
        """The clues given, and the answer once it is over."""
        solved = ((self.answer.right[0],),) if self.over else ()
        return tuple((clue,) for clue in self.clues[: self.given]) + solved

    def judged(self, right: bool) -> tuple["Clues", Judged]:
        """After a guess that check() or the model has judged."""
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
        return Clues(answer=self.answer, clues=self.clues, given=given, over=over)
