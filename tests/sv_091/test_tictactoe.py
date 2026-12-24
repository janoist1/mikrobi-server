"""The rules, the robot's move and every position that a game can reach."""

from random import Random

import pytest

from mikrobi.play import tictactoe
from mikrobi.play.tictactoe import CHILD, ROBOT, Cells, TicTacToe, winner

BACKWARDS = tuple(reversed(range(9)))


def at(picture: str, careless: int = 9) -> TicTacToe:
    cells = tuple({"X": CHILD, "O": ROBOT}.get(cell) for cell in picture)
    assert len(cells) == 9
    return TicTacToe(cells=cells, order=BACKWARDS, careless=careless)


def test_a_game_that_the_child_wins() -> None:
    game = at("XX.OO....")
    after, placed = game.play(2)
    assert (placed.cell, placed.answer, placed.winner, placed.over) == (2, None, CHILD, True)
    assert after.over and after.free == () and game.cells[2] is None
    assert after.view == (("X", "X", "X"), ("O", "O", ""), ("", "", ""))


def test_the_robot_takes_its_win_before_it_blocks() -> None:
    after, placed = at("XX.OO....").play(8)
    assert (placed.answer, placed.winner, placed.over) == (5, ROBOT, True)
    assert after.over


def test_a_draw_has_no_winner() -> None:
    after, placed = at("XOXXOOOX.").play(8)
    assert (placed.answer, placed.winner, placed.over) == (None, None, True)
    assert after.over


def test_the_robot_blocks_but_for_the_one_time_it_overlooks() -> None:
    assert at("X...O....").play(1)[1].answer == 2
    assert at("X...O....", careless=2).play(1)[1].answer == 8


@pytest.mark.parametrize("cell", [0, 4, -1, 9])
def test_an_illegal_move_is_refused(cell: int) -> None:
    with pytest.raises(ValueError, match="cell"):
        at("X...O....").play(cell)


def test_nothing_is_played_after_the_end() -> None:
    with pytest.raises(ValueError, match="cell"):
        at("XXXOO....").play(8)


def put(cells: Cells, cell: int, mark: tictactoe.Mark) -> Cells:
    return (*cells[:cell], mark, *cells[cell + 1 :])


def follow(game: TicTacToe, seen: set[TicTacToe], ends: set[object]) -> None:
    if game in seen:
        return
    seen.add(game)
    assert abs(game.cells.count(CHILD) - game.cells.count(ROBOT)) <= 1
    if game.over:
        ends.add(winner(game.cells))
        assert winner(game.cells) or None not in game.cells
        return
    assert winner(game.cells) is None and game.free
    for cell in game.free:
        after, placed = game.play(cell)
        expected = put(game.cells, cell, CHILD)
        if placed.answer is None:
            assert winner(expected) is CHILD or None not in expected
        else:
            could_win = any(
                winner(put(expected, i, ROBOT)) is ROBOT for i in game.free if i != cell
            )
            assert expected[placed.answer] is None
            expected = put(expected, placed.answer, ROBOT)
            assert (placed.winner is ROBOT) is could_win, "it missed its own win"
        assert after.cells == expected
        follow(after, seen, ends)


@pytest.mark.parametrize("robot_first", [False, True])
def test_every_position_is_legal_and_every_game_can_be_won_and_lost(robot_first: bool) -> None:
    for seed in range(60):
        ends: set[object] = set()
        follow(tictactoe.start(Random(seed), robot_first=robot_first), set(), ends)
        assert {CHILD, ROBOT} <= ends


def test_the_same_move_gets_the_same_answer() -> None:
    """The caller may throw a state away and ask again."""
    game = tictactoe.start(Random(5))
    assert game.play(4) == game.play(4)
    assert tictactoe.start(Random(5)) == game


def test_a_child_that_sees_threes_wins_often_enough() -> None:
    """It completes its own three, then blocks, and is random otherwise."""
    rng, won = Random(1), 0
    for _ in range(400):
        game = tictactoe.start(rng)
        while not game.over:
            threats = [
                cell
                for who in (CHILD, ROBOT)
                for cell in game.free
                if winner(put(game.cells, cell, who)) is who
            ]
            game = game.play((threats or [rng.choice(game.free)])[0])[0]
        won += winner(game.cells) is CHILD
    assert 80 < won < 320
