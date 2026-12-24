"""What the games have in common."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol


class Source(Protocol):
    """Where chance comes from, for example random.Random."""

    def shuffle(self, x: list[Any], /) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Outcome:
    """What the rules decided. Each game adds its own facts."""

    over: bool = False


type View = Sequence[Sequence[str]]
"""Rows of values that a board page can draw. An empty one is a free cell."""
