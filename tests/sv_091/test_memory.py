"""Pairs: the cards that a sentence names, the rules and a whole game."""

from random import Random

import pytest

from mikrobi.play import memory
from mikrobi.play.memory import Memory, Refusal, Refused, Turned, cards

ROW = Memory(cards=("a", "b", "c", "a", "b", "c"))


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("Kettő és öt", [2, 5]), ("a kettest meg az ötöst!", [2, 5]), ("25", [2, 5]),
        ("2, 5", [2, 5]), ("huszonöt", [2, 5]), ("Hát, a hatos", [6]), ("hármat és hatot", [3, 6]),
        ("nyolcas meg a harmadik", [8, 3]), ("3-at és 5-öt", [3, 5]), ("a 4-es meg a 2-es", [4, 2]),
        ("az egyes", [1]), ("egy és négy", [1, 4]), ("Fordítsd fel a hetest!", [7]),
        ("az elsőt meg a másodikat, légyszi", [1, 2]), ("Három! Az a három!", [3]),
        ("nem a hármas, a négyes", [4]), ("három, nem, négy", [4]), ("a 9-es", [9]),
        ("kettő, nem is, inkább hét", [7]),
    ],
)  # fmt: skip
def test_cards_that_are_named(text: str, numbers: list[int]) -> None:
    assert cards(text, 8) == tuple(number - 1 for number in numbers)


@pytest.mark.parametrize(
    "text",
    ["három vagy négy", "nem a hármas", "három, nem", "kettő és három, nem, négy", "három..."],
)
def test_no_card_when_it_is_not_clear(text: str) -> None:
    assert cards(text, 8) == ()


@pytest.mark.parametrize(
    "text",
    [
        "", "Mi az?", "Állíts be öt perces időzítőt!", "ott", "Fordíts fel egy kártyát!",
        "fordíts fel egyet", "Hat éves vagyok.", "Hát, unom.", "Hol a kettes?", "igen",
        "Nem akarok játszani.", "a görényes",
    ],
)  # fmt: skip
def test_other_talk_names_no_card(text: str) -> None:
    assert cards(text, 8) is None


def test_a_twelve_is_a_card_only_where_there_are_twelve() -> None:
    assert cards("12", 12) == (11,)
    assert cards("12", 8) == (0, 1)


def test_two_cards_in_one_turn_or_in_two() -> None:
    game, turned = ROW.turn((0, 3))
    assert turned == Turned(cards=(0, 3), pair=True) and game.found == {0, 3} and not game.shown
    game, turned = ROW.turn((0,))
    assert turned == Turned(cards=(0,), pair=None) and game.shown == (0,) and game.tries == 0
    game, turned = game.turn((1,))
    assert turned == Turned(cards=(1,), pair=False) and game.shown == (0, 1) and game.tries == 1
    assert game.view == (("a", "b", "3"), ("4", "5", "6"))
    game, _ = game.turn((2,))
    assert game.shown == (2,) and game.view == (("1", "2", "c"), ("4", "5", "6"))


def test_a_card_that_waits_may_be_named_again() -> None:
    waiting = ROW.turn((0,))[0]
    assert waiting.turn((0, 3))[1] == Turned(cards=(3,), pair=True)


@pytest.mark.parametrize(
    ("named", "why", "about"),
    [
        ((6,), Refusal.NO_SUCH, (6,)), ((2, 9), Refusal.NO_SUCH, (9,)),
        ((1,), Refusal.FOUND, (1,)), ((2, 4), Refusal.FOUND, (4,)), ((2,), Refusal.OPEN, (2,)),
    ],
)  # fmt: skip
def test_what_cannot_be_turned_changes_nothing(
    named: tuple[int, ...], why: Refusal, about: tuple[int, ...]
) -> None:
    game = ROW.turn((1, 4))[0].turn((2,))[0]
    assert game.turn(named) == (game, Refused(why=why, cards=about))


def test_too_many_cards_are_no_move() -> None:
    for game, named in ((ROW, (0, 1, 2)), (ROW.turn((0,))[0], (1, 2)), (ROW, ())):
        with pytest.raises(ValueError, match="cards"):
            game.turn(named)


@pytest.mark.parametrize("pairs", [3, 4, 6])
def test_a_whole_game(pairs: int) -> None:
    pictures = [f"p{n}" for n in range(9)]
    game = memory.start(Random(pairs), pictures, pairs=pairs)
    assert game == memory.start(Random(pairs), pictures, pairs=pairs)
    assert len(game.cards) == 2 * pairs and len(set(game.cards)) == pairs
    assert sum(map(len, game.view)) == 2 * pairs
    for picture in sorted(set(game.cards)):
        assert not game.over
        one, two = (at for at, card in enumerate(game.cards) if card == picture)
        game, turned = game.turn((one, two))
        assert turned.over is game.over
    assert game.over and game.tries == pairs
    assert sorted(card for row in game.view for card in row) == sorted(game.cards)
    with pytest.raises(ValueError, match="over"):
        game.turn((0,))


@pytest.mark.parametrize(("pictures", "pairs"), [(["a", "a"], 2), (["a"], 2), (list("abcdefg"), 7)])
def test_the_pictures_must_do(pictures: list[str], pairs: int) -> None:
    with pytest.raises(ValueError, match="pairs"):
        memory.start(Random(1), pictures, pairs=pairs)
