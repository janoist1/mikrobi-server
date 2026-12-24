"""What a robot says about its hearing (contracts/tools/tuning). Nobody tunes it by voice."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Knob:
    name: str
    unit: str
    value: int
    """In force now."""
    wanted: int
    """In force after the present turn."""
    default: int
    low: int
    high: int
    step: int

    def allows(self, value: int) -> bool:
        within = self.low <= value <= self.high and value % self.step == 0
        return within or value == self.default


@dataclass(frozen=True, slots=True)
class Hearing:
    revision: int
    """Of the wanted values. A change has to name it, so nobody overwrites what he has not seen."""
    knobs: Mapping[str, Knob]


@dataclass(frozen=True, slots=True)
class Tuned:
    waits: bool
    """The robot has taken the change, and it is in force when the present turn is over."""


def hearing(data: Mapping[str, Any]) -> Hearing:
    """Pre: the registry has checked `data`."""
    knobs = (
        Knob(
            *(found[key] for key in ("name", "unit", "value", "wanted", "default")),
            *(found[key] for key in ("min", "max", "step")),
        )
        for found in data["values"]
    )
    return Hearing(data["revision"], {knob.name: knob for knob in knobs})
