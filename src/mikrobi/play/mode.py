"""What the games have in common, for the dialogue.

    state, result = state.heard("fent jobbra")

An Outcome was decided by the rules. A Note asks the model to decide or to ask back, and the
game goes on from the new state. None means that the words are not for the game.
A state is a value: nothing changes in place, and the caller may throw the new one away.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol


class Source(Protocol):
    """Where chance comes from, for example random.Random."""

    def shuffle(self, x: list[Any], /) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Outcome:
    """What the rules decided. Each game adds its own facts."""

    over: bool = False


class Ask(StrEnum):
    JUDGE = "judge"
    """The words may be an answer or a move. The rules cannot tell."""
    WHICH = "which"
    """They are about a move, but not clear."""


@dataclass(frozen=True, slots=True)
class Note:
    ask: Ask
    among: tuple[int, ...] = ()
    """The cells or cards, from 0, that may be meant. Empty if there is no telling."""


type Result = Outcome | Note | None

type View = Sequence[Sequence[str]]
"""Rows of values that a board page can draw. An empty one is a free cell."""


class Waiting(StrEnum):
    """What an open game waits for. How long that takes is not decided here."""

    RIDDLE = "riddle"
    QUIZ = "quiz"
    MOVE = "move"


class Mode(Protocol):
    @property
    def over(self) -> bool: ...

    @property
    def waits(self) -> Waiting | None:
        """None once it is over."""
        ...

    @property
    def view(self) -> View: ...

    def heard(self, text: str) -> tuple["Mode", Result]: ...

    def complete(self, text: str) -> bool:
        """Whether the words are already a whole answer or move. Cheap enough for each partial
        result of the recognizer, as is right()."""
        ...

    def right(self, text: str) -> bool:
        """Whether they are an answer that is known to be right."""
        ...

    def keeps(self, text: str) -> bool:
        """Whether a stop or a farewell belongs to the game, because it is the answer.

        Pre: `text` is one.
        """
        ...
