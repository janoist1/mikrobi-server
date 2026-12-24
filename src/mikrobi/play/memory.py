"""Memory: find the pairs among cards that lie face down. The package tells the source.

Cards count from 0 here. Children say them from 1.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from mikrobi.language import pack
from mikrobi.language.text import Words, words
from mikrobi.play.mode import Ask, Note, Outcome, Source, View, Waiting
from mikrobi.play.speech import Said, finished, settle

lang = pack.play


def said(text: str, count: int) -> Said[tuple[int, ...]]:
    """`count` is how many cards lie there."""

    def read(words: Words) -> tuple[list[tuple[int, ...]], Words]:
        found, left = lang.cards(words, count)
        return [tuple(number - 1 for number in found)] if found else [], left

    def both(one: tuple[int, ...], other: tuple[int, ...]) -> tuple[int, ...]:
        return one + other

    return settle(text, read, both)


def meant(named: Said[tuple[int, ...]]) -> tuple[int, ...] | None:
    """See cards(). It does not look at the words beside them."""
    found = tuple(dict.fromkeys(named.value or ()))
    # "Two and three, no, four" does not say which of the two is meant.
    if named.doubt or len(named.replaced or ()) > len(found):
        return ()
    return found or None


def cards(text: str, count: int) -> tuple[int, ...] | None:
    """The cards in the order they were said, also if there is no such card. Empty if it is not
    clear which, None if the words are about something else."""
    named = said(text, count)
    return None if named.left else meant(named)


@dataclass(frozen=True, slots=True, kw_only=True)
class Turned(Outcome):
    cards: tuple[int, ...]
    """One or two, those that this move turned up."""
    pair: bool | None
    """None while the first card waits for the second one."""


class Refusal(StrEnum):
    NO_SUCH = "no such card"
    FOUND = "found before"
    OPEN = "already open"


@dataclass(frozen=True, slots=True, kw_only=True)
class Refused(Outcome):
    why: Refusal
    cards: tuple[int, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Memory:
    cards: tuple[str, ...]
    """What is on them. Each picture is there twice."""
    found: frozenset[int] = frozenset()
    shown: tuple[int, ...] = ()
    """Face up without a pair: one that waits, or two that differ until the next move."""
    tries: int = 0

    @property
    def over(self) -> bool:
        return len(self.found) == len(self.cards)

    @property
    def waiting(self) -> tuple[int, ...]:
        return self.shown if len(self.shown) == 1 else ()

    @property
    def view(self) -> View:
        """The picture of a card that is face up, or else its number from 1."""
        up = self.found | set(self.shown)
        row = 3 if len(self.cards) == 6 else 4
        shown = [card if at in up else str(at + 1) for at, card in enumerate(self.cards)]
        return tuple(tuple(shown[at : at + row]) for at in range(0, len(shown), row))

    @property
    def waits(self) -> Waiting | None:
        return None if self.over else Waiting.MOVE

    def heard(self, text: str) -> tuple["Memory", Outcome | Note | None]:
        named = said(text, len(self.cards))
        among = meant(named)
        if self.over or among is None:
            return self, None
        if named.left:  # One number stands in many a sentence, two are seldom chance.
            return self, Note(Ask.JUDGE, among) if len(among) == 2 else None
        if not among or len(self.waiting + self.adds(among)) > 2:
            return self, Note(Ask.WHICH, among)
        return self.turn(among)

    def complete(self, text: str) -> bool:
        among = cards(text, len(self.cards)) or ()
        if self.over or len(self.waiting + self.adds(among)) != 2:
            return False
        # "35" may be two cards, but also a number that goes on or was misheard.
        joined = any((lang.number(word) or 0) > len(self.cards) for word in words(text))
        return not joined and finished(text)

    def right(self, text: str) -> bool:
        return False

    def keeps(self, text: str) -> bool:
        return False

    def adds(self, named: tuple[int, ...]) -> tuple[int, ...]:
        """What `named` turns up beside the card that waits."""
        return tuple(card for card in dict.fromkeys(named) if card not in self.waiting)

    def turn(self, named: tuple[int, ...]) -> tuple["Memory", Turned | Refused]:
        """Pre: one or two cards, together with the one that waits."""
        new = self.adds(named)
        if self.over or not named or len(self.waiting + new) > 2:
            raise ValueError("the game is over, or these are not one or two cards")
        if refused := self._refused(named, new):
            return self, refused
        opened = self.waiting + new
        if len(opened) == 1:
            return self._with(self.found, opened, self.tries), Turned(cards=new, pair=None)
        pair = self.cards[opened[0]] == self.cards[opened[1]]
        found = self.found.union(opened) if pair else self.found
        game = self._with(found, () if pair else opened, self.tries + 1)
        return game, Turned(cards=new, pair=pair, over=game.over)

    def _refused(self, named: tuple[int, ...], new: tuple[int, ...]) -> Refused | None:
        checks = (
            (Refusal.NO_SUCH, tuple(card for card in new if not 0 <= card < len(self.cards))),
            (Refusal.FOUND, tuple(card for card in new if card in self.found)),
            (Refusal.OPEN, () if new else named),
        )
        return next((Refused(why=why, cards=about) for why, about in checks if about), None)

    def _with(self, found: frozenset[int], shown: tuple[int, ...], tries: int) -> "Memory":
        return Memory(cards=self.cards, found=found, shown=shown, tries=tries)


def start(rng: Source, pictures: Sequence[str], *, pairs: int) -> Memory:
    """Some of the pictures, each on two cards."""
    if not 2 <= pairs <= min(len(set(pictures)), lang.MOST_CARDS // 2):
        raise ValueError("there are not enough pictures or names for so many pairs")
    drawn = list(dict.fromkeys(pictures))
    rng.shuffle(drawn)
    cards = drawn[:pairs] * 2
    rng.shuffle(cards)
    return Memory(cards=tuple(cards))
