"""Tic-tac-toe against the robot. Cells count from 0, row by row. The package tells the source."""

from dataclasses import dataclass
from enum import StrEnum

from mikrobi.play import places
from mikrobi.play.mode import Ask, Note, Outcome, Source, View, Waiting
from mikrobi.play.places import Marks
from mikrobi.play.speech import Said, corrects, finished


class Mark(StrEnum):
    CHILD = "X"
    ROBOT = "O"


CHILD, ROBOT = Mark.CHILD, Mark.ROBOT
type Cells = tuple[Mark | None, ...]

_LINES = (
    (0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6),
)  # fmt: skip


def winner(cells: Cells) -> Mark | None:
    return next(
        (cells[a] for a, b, c in _LINES if cells[a] and cells[a] == cells[b] == cells[c]), None
    )


def _put(cells: Cells, cell: int, mark: Mark) -> Cells:
    return (*cells[:cell], mark, *cells[cell + 1 :])


def _wins(cells: Cells, mark: Mark, order: tuple[int, ...]) -> int | None:
    free = (cell for cell in order if cells[cell] is None)
    return next((cell for cell in free if winner(_put(cells, cell, mark)) is mark), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class Placed(Outcome):
    cell: int
    """Of the child."""
    answer: int | None
    """The robot's cell. None if the child's move was the last one."""
    winner: Mark | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Taken(Outcome):
    cell: int
    by: Mark


@dataclass(frozen=True, slots=True, kw_only=True)
class TicTacToe:
    cells: Cells = (None,) * 9
    order: tuple[int, ...]
    """What the robot takes first when nothing is urgent. Drawn at the start, so that a move
    needs no chance."""
    careless: int
    """The one move of the child, from 1, after which the robot does not see its two in a line."""
    half: Marks = frozenset()
    """What was said of a place in the last turn, if that was not enough: "at the bottom"."""

    @property
    def over(self) -> bool:
        return winner(self.cells) is not None or None not in self.cells

    @property
    def free(self) -> tuple[int, ...]:
        return () if self.over else tuple(i for i, mark in enumerate(self.cells) if mark is None)

    @property
    def view(self) -> View:
        shown = tuple(mark.value if mark else "" for mark in self.cells)
        return shown[:3], shown[3:6], shown[6:]

    @property
    def waits(self) -> Waiting | None:
        return None if self.over else Waiting.MOVE

    def heard(self, text: str) -> tuple["TicTacToe", Outcome | Note | None]:
        if self.over:
            return self, None
        place, among = self._place(text)
        game = self._with(self.cells)
        one = among[0] if among and len(among) == 1 else None
        if place.left:
            return game, None if one is None else Note(Ask.JUDGE, (one,))
        if among is None:
            return game, None
        if one is None:
            half = place.value if among and place.value else frozenset[str]()
            return self._with(self.cells, half), Note(Ask.WHICH, among)
        if mark := self.cells[one]:
            return game, Taken(cell=one, by=mark)
        return game.play(one)

    def _place(self, text: str) -> tuple[Said[Marks], tuple[int, ...] | None]:
        """The half from the last turn completes this one, unless that was taken back."""
        place = places.said(text)
        among = places.meant(place)
        if place.value and self.half and not place.doubt and not corrects(text):
            whole = places.fitting(self.half | place.value)
            if len(whole) == 1:
                return place, whole
        return place, among

    def complete(self, text: str) -> bool:
        place, among = self._place(text)
        one = among is not None and len(among) == 1
        return one and not (self.over or place.left) and finished(text)

    def right(self, text: str) -> bool:
        return False

    def keeps(self, text: str) -> bool:
        return False

    def play(self, cell: int) -> tuple["TicTacToe", Placed]:
        """The child's move and the robot's answer. Pre: `cell` is in `free`."""
        if cell not in self.free:
            raise ValueError("the cell is not free")
        game, answer = self._with(_put(self.cells, cell, CHILD)), None
        if not game.over:
            answer = game._best()
            game = game._with(_put(game.cells, answer, ROBOT))
        won = winner(game.cells)
        return game, Placed(cell=cell, answer=answer, winner=won, over=game.over)

    def _with(self, cells: Cells, half: Marks = frozenset()) -> "TicTacToe":
        return TicTacToe(cells=cells, order=self.order, careless=self.careless, half=half)

    def _best(self) -> int:
        """Its own three always, the child's nearly always."""
        cell = _wins(self.cells, ROBOT, self.order)
        if cell is None and self.cells.count(CHILD) != self.careless:
            cell = _wins(self.cells, CHILD, self.order)
        return next(i for i in self.order if self.cells[i] is None) if cell is None else cell


def start(rng: Source, *, robot_first: bool = False) -> TicTacToe:
    order, careless = list(range(9)), [2, 3]
    rng.shuffle(order)
    rng.shuffle(careless)
    game = TicTacToe(order=tuple(order), careless=careless[0])
    return game._with(_put(game.cells, game._best(), ROBOT)) if robot_first else game
