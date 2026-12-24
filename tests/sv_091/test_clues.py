"""Guessing by clues. The word and its clues are made up for the test."""

import pytest

from mikrobi.play.answer import Answer
from mikrobi.play.clues import Clue, Clues, GivenUp, Judged

JUG = Clues(answer=Answer(right=("a kancsó", "korsó")), clues=("one", "two", "three"), given=1)


def test_every_miss_brings_the_next_clue_until_none_is_left() -> None:
    game = JUG
    assert game.view == (("one",),)
    game, judged = game.judged(False)
    assert judged == Judged(right=False, clue=1) and game.view == (("one",), ("two",))
    game, judged = game.judged(False)
    assert judged == Judged(right=False, clue=2) and not game.over
    game, judged = game.judged(False)
    assert judged == Judged(right=False, over=True) and game.over
    assert game.view[-1] == ("a kancsó",) and JUG.given == 1


def test_a_right_guess_ends_it() -> None:
    game, judged = JUG.judged(True)
    assert judged == Judged(right=True, over=True) and game.over
    assert game.view == (("one",), ("a kancsó",))


def test_the_word_is_not_shown_before_the_end() -> None:
    game, seen = JUG, list(JUG.view)
    while not game.over:
        seen += game.view
        game = game.judged(False)[0]
    assert ("a kancsó",) not in seen


def test_a_clue_can_be_asked_for() -> None:
    game, clue = JUG.next_clue()
    assert clue == Clue(clue=1) and game.given == 2
    game, clue = game.next_clue()[0].next_clue()
    assert clue == Clue(clue=None) and game.given == 3 and not game.over


def test_giving_up_ends_it() -> None:
    game, given_up = JUG.give_up()
    assert given_up == GivenUp(over=True) and game.over


def test_nothing_happens_after_the_end() -> None:
    over = JUG.give_up()[0]
    for move in (lambda: over.judged(True), over.next_clue, over.give_up):
        with pytest.raises(ValueError, match="over"):
            move()


@pytest.mark.parametrize("given", [-1, 4])
def test_no_more_clues_than_there_are(given: int) -> None:
    with pytest.raises(ValueError, match="clues"):
        Clues(answer=JUG.answer, clues=JUG.clues, given=given)
