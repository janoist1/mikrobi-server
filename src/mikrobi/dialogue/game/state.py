"""One game of one robot. The package contract states the rules."""

from collections.abc import Sequence
from typing import Protocol

from mikrobi.dialogue.game.tags import Kind, Tag
from mikrobi.language import pack
from mikrobi.language.request import is_request
from mikrobi.language.text import folded

ASKED_BYTES = 1_200  # Of the solutions in a note, the newest ones.
SILENT = 2  # Replies in a row without a report, and the game is over.


class Asked(Protocol):
    """What the household was asked. SV-071 `memory.asked` keeps it."""

    def latest(self, kind: str) -> Sequence[str]:
        """Solutions, the newest first."""
        ...

    def add(self, kind: str, solution: str) -> None: ...


def about(text: str, answer: str) -> bool:
    """`answer` is our latest one. A yes to an offer in it is about the game as well.

    A wide rule: the note leaves it to the model whether anybody wants to play.
    """
    return _names_game(text) or (_names_game(answer) and is_request(folded(text), pack.game.YES))


def _names_game(text: str) -> bool:
    return any(word.startswith(pack.game.STEMS) for word in folded(text))


def stops(text: str) -> bool:
    return "?" not in text and is_request(folded(text), pack.game.STOPS)


class Game:
    def __init__(self, asked: Asked | None) -> None:
        self._asked = asked
        self.end()

    def end(self) -> None:
        self._open: Tag | None = None
        self.right = self.total = 0
        self._silent = 0
        self._cut = self._cut_before = False

    @property
    def running(self) -> bool:
        return self._open is not None

    @property
    def open(self) -> Tag | None:
        """The question that waits for an answer, with its solution."""
        return self._open

    def stopped_by(self, text: str) -> bool:
        return self.running and stops(text) and not self.may_solve(text)

    def may_solve(self, text: str) -> bool:
        """Without a game it would be a stop, but here it may be the answer."""
        if self._open is None:
            return False
        solution = folded(self._open.solution)
        signs = {
            sign for sign in pack.game.SIGNS if any(word.startswith(sign[0]) for word in solution)
        }
        return is_request(folded(text), pack.game.ANSWERS | signs)

    def note(self) -> str:
        """For the reply that starts now. Until commit() it counts as cut off."""
        said = [self._state(), self._used()]
        self._cut_before, self._cut = self._cut, self.running
        return " ".join(part for part in said if part)

    def _state(self) -> str:
        if self._open is None:
            return pack.game.MAYBE
        quiz = self._open.kind is Kind.QUIZ
        return pack.game.running(
            pack.game.QUIZ_GAME if quiz else pack.game.RIDDLE_GAME,
            self.total,
            self.right,
            self._open.question,
            self._open.solution,
            cut=self._cut,
        )

    def _used(self) -> str:
        if self._asked is None:
            return ""
        kinds = [self._open.kind] if self._open else [Kind.RIDDLE, Kind.QUIZ]
        lists = []
        for kind in kinds:
            room, listed = ASKED_BYTES // len(kinds), []
            for solution in self._asked.latest(kind):
                room -= len(solution.encode()) + 2
                if room < 0:
                    break
                listed.append(solution)
            if listed:
                lists.append((kind, listed))
        return pack.game.used(lists) if lists else ""

    def skip(self) -> None:
        """The reply that note() was for is about something else. All stays as it was."""
        self._cut = self._cut_before

    def commit(self, tag: Tag | None) -> bool:
        """Pre: the reply that note() was for was played to its end. `tag` is its report.

        True if it has asked a new question.
        """
        self._cut = False
        if tag is None:
            self._silent += 1
            if self._silent >= SILENT:
                self.end()
            return False
        self._silent = 0
        before = self._open
        self._count(tag)
        if tag.kind is Kind.OVER:
            self.end()
            return False
        if before is not None and tag.kind is not before.kind:
            self.right = self.total = 0
        new = before is None or folded(tag.solution) != folded(before.solution)
        if new and self._asked is not None:
            self._asked.add(tag.kind, tag.solution)
        self._open = tag
        return new

    def _count(self, tag: Tag) -> None:
        if self._open is not None and tag.right is not None:
            closed = tag.kind is Kind.OVER or folded(tag.solution) != folded(self._open.solution)
            self.total += closed
            self.right += closed and tag.right

    def close(self, tag: Tag) -> tuple[str, ...]:
        """The result, for a last reply that has no words. Empty without a game."""
        if not self.running:
            return ()
        self._count(tag)
        return self.result()

    def result(self) -> tuple[str, ...]:
        """The last words of a game that somebody ended. It is over after this."""
        right, total = self.right, self.total
        self.end()
        if not right:
            return (pack.game.NONE_RIGHT,)
        if right == total == 1:
            return (pack.game.THE_ONLY_ONE_RIGHT,)
        if right == total:
            return (pack.game.all_right(total),)
        return (pack.game.some_right(right, total),)
