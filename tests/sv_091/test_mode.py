"""The contract that the dialogue will use: words in, a new state and a result as data out."""

import copy
from random import Random
from time import perf_counter

import pytest

from mikrobi.play import memory, tictactoe
from mikrobi.play.answer import Answer
from mikrobi.play.clues import Clue, Clues, GivenUp, Judged
from mikrobi.play.memory import Memory, Refusal, Refused, Turned
from mikrobi.play.mode import Ask, Mode, Note, Outcome, Waiting
from mikrobi.play.tictactoe import CHILD, Placed, Taken, TicTacToe

BOARD = TicTacToe(order=tuple(range(9)), careless=9)
PAIRS = Memory(cards=("a", "b", "c", "a", "b", "c"))
WORD = Clues(answer=Answer(right=("a kancsó",)), clues=("one", "two"), given=1)
QUIZ = Clues(answer=Answer(right=("a vidra",), wrong=("a borz",)), kind=Waiting.QUIZ)
DOZEN = Clues(answer=Answer(right=("tizenkettő",)))
MODES: list[Mode] = [BOARD, PAIRS, WORD, QUIZ]
TALK = ["", "Hol vagy?", "Mesélj valamit!", "igen", "Éhes vagyok, mikor lesz vacsora?"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("text", TALK)
def test_other_talk_is_not_for_the_game(mode: Mode, text: str) -> None:
    assert mode.heard(text) == (mode, None)
    assert not (mode.complete(text) or mode.right(text) or mode.keeps(text))


@pytest.mark.parametrize("mode", MODES)
def test_words_change_nothing_in_place(mode: Mode) -> None:
    before = copy.deepcopy(mode)
    for text in ("B2", "alulra", "egy és négy", "három", "a kancsó", "a vidra", "feladom"):
        assert mode.heard(text) == mode.heard(text)
    assert mode == before


def test_each_names_what_it_waits_for() -> None:
    assert [mode.waits for mode in MODES] == ["move", "move", "riddle", "quiz"]


def test_a_game_that_is_over_takes_no_words() -> None:
    board = TicTacToe(cells=(CHILD,) * 3 + (None,) * 6, order=BOARD.order, careless=9)
    pairs = Memory(cards=("a", "a"), found=frozenset({0, 1}))
    ended: list[tuple[Mode, str]] = [
        (board, "C3"),
        (pairs, "egy és kettő"),
        (WORD.judged(True)[0], "a kancsó"),
    ]
    ended.append((QUIZ.heard("a borz")[0], "a vidra"))
    for over, text in ended:
        assert over.over and over.waits is None and over.heard(text) == (over, None)
        assert not (over.complete(text) or over.right(text) or over.keeps(text))


def test_a_place_becomes_a_move() -> None:
    game, result = BOARD.heard("Középre!")
    assert result == Placed(cell=4, answer=0, winner=None) and game.cells[4] is CHILD
    assert game.heard("A közepére")[1] == Taken(cell=4, by=CHILD)
    assert game.heard("B2 vagy C3")[1] == Note(Ask.WHICH, (4, 8))
    assert game.heard("Szerintem a C3 szép.")[1] == Note(Ask.JUDGE, (8,))


@pytest.mark.parametrize(
    ("first", "then", "cell"),
    [
        ("alulra", "jobbra", 8), ("alulra", "középre", 7), ("a bal oldalra", "középre", 3),
        ("a sarokba", "fent jobbra", 2), ("a felső sarokba", "a balba", 0), ("alulra", "A1", 0),
        ("alulra", "nem, inkább középre", 4),
    ],
)  # fmt: skip
def test_the_second_half_of_a_place(first: str, then: str, cell: int) -> None:
    game, note = BOARD.heard(first)
    assert isinstance(note, Note) and note.ask is Ask.WHICH and len(note.among) > 1
    assert game.cells == BOARD.cells and game.complete(then)
    placed = game.heard(then)[1]
    assert isinstance(placed, Placed) and placed.cell == cell


def test_the_first_half_is_forgotten_after_one_turn() -> None:
    game = BOARD.heard("alulra")[0].heard("Hol vagy?")[0]
    assert game == BOARD
    game, note = BOARD.heard("alulra")[0].heard("Mégse! Jobbra!")
    assert note == Note(Ask.WHICH, (2, 5, 8)) and game.half == {"right"}


def test_cards_become_a_move() -> None:
    game, result = PAIRS.heard("Az egyes!")
    assert result == Turned(cards=(0,), pair=None)
    assert game.heard("a négyes")[1] == Turned(cards=(3,), pair=True)
    assert game.heard("a kilences")[1] == Refused(why=Refusal.NO_SUCH, cards=(8,))
    assert game.heard("kettő és három")[1] == Note(Ask.WHICH, (1, 2))
    assert game.heard("kettő vagy három")[1] == Note(Ask.WHICH)
    assert game.heard("Hat éves vagyok.")[1] is None
    assert PAIRS.heard("kettő, öt, szép pár")[1] == Note(Ask.JUDGE, (1, 4))


def test_guesses_go_through_the_check() -> None:
    assert WORD.heard("Kancsó?")[1] == Judged(right=True, over=True)
    assert WORD.heard("bögre")[1] == Note(Ask.JUDGE)
    assert WORD.heard("nem a kancsó")[1] == Note(Ask.JUDGE)
    assert WORD.heard("Segítség!")[1] == Clue(clue=1)
    assert WORD.heard("Na jó, feladom.")[1] == GivenUp(over=True)
    assert QUIZ.heard("a borz")[1] == Judged(right=False, over=True)


@pytest.mark.parametrize(
    ("mode", "text", "complete", "right"),
    [
        (BOARD, "B2", True, False), (BOARD, "alulra", False, False), (BOARD, "B2 és", False, False),
        (BOARD, "B2, nem", False, False), (BOARD, "a bal", False, False),
        (PAIRS, "kettő", False, False), (PAIRS, "kettő meg", False, False),
        (PAIRS, "kettő meg öt", True, False), (PAIRS.heard("három")[0], "öt", True, False),
        (PAIRS, "35", False, False), (PAIRS, "harmincöt", False, False),
        (PAIRS.heard("három")[0], "35", False, False), (PAIRS, "3 5", True, False),
        (PAIRS, "három és öt", True, False), (DOZEN, "tizen", False, False),
        (DOZEN, "tizenkettő", True, True), (DOZEN, "harminc", False, False),
        (PAIRS, "kettő, három, négy", False, False), (WORD, "a kancsó", True, True),
        (WORD, "bögre", False, False), (WORD, "a kancsó vagy", False, False),
        (WORD, "a kancsó, mert", False, True), (QUIZ, "a borz", True, False),
        (QUIZ, "nem a borz", False, False), (QUIZ, "a borz, nem, a vidra", True, True),
    ],
)  # fmt: skip
def test_whether_the_words_are_enough(mode: Mode, text: str, complete: bool, right: bool) -> None:
    assert (mode.complete(text), mode.right(text)) == (complete, right)


def test_a_stop_belongs_to_a_game_only_as_its_answer() -> None:
    word = Clues(answer=Answer(right=("a viszlát",)))
    sign = Clues(answer=Answer(right=("a stoplámpa",), wrong=("a kanna",)))
    assert word.keeps("Viszlát!") and sign.keeps("Stop!")
    for mode in MODES:
        assert not any(mode.keeps(text) for text in ("Viszlát!", "Stop!", "Elég volt!", "Szia!"))
    assert not word.keeps("Stop!") and not sign.keeps("Viszlát!")


def test_a_whole_game_of_each_kind_by_voice() -> None:
    rng = Random(3)
    board = tictactoe.start(rng)
    result: object = None
    while not board.over:
        cell = rng.choice(board.free)
        board, result = board.heard(f"Legyen a {'ABC'[cell % 3]}{cell // 3 + 1}!")
        assert isinstance(result, Placed) and result.cell == cell and result.over is board.over
    pairs = memory.start(rng, ["a", "b", "c", "d"], pairs=4)
    for picture in "abcd":
        one, two = (at + 1 for at, card in enumerate(pairs.cards) if card == picture)
        pairs = pairs.heard(f"a {one}-es")[0]
        pairs, result = pairs.heard(f"és a {two}-es")
        assert isinstance(result, Turned) and result.pair
    assert pairs.over
    word, note = WORD.heard("bögre")
    assert note == Note(Ask.JUDGE) and word == WORD
    word, _ = word.judged(False)
    word, result = word.heard("Megvan, a kancsó!")
    assert word.over and result == Judged(right=True, over=True)


def test_a_result_holds_no_sentence() -> None:
    texts = ("B2", "alulra", "egy és négy", "kancsó", "bögre", "feladom", "a borz", "segíts")
    results = [mode.heard(text)[1] for mode in MODES for text in texts]
    assert all(result is None or isinstance(result, Outcome | Note) for result in results)


LONG = ("szerintem, nem, várj, a borz vagy inkább huszonötöt fent jobbra és " * 5)[:300]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("text", ["Szerintem a borz, nem, várj, a vidra!", LONG, "x " * 50_000])
def test_a_check_is_cheap(mode: Mode, text: str) -> None:
    """It runs for each partial result of the recognizer. Generous, for a busy machine."""
    took = []
    for _ in range(20):
        began = perf_counter()
        mode.complete(text)
        mode.right(text)
        took.append(perf_counter() - began)
    assert min(took) < 0.01
