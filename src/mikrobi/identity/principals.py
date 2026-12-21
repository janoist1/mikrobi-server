"""Immutable identity values. Only admission decides which principal a connection gets."""

from dataclasses import dataclass
from enum import StrEnum


class Redacted:
    """Base of every record that names an identity or a policy. Its text shows only the type.

    This covers repr, str, format and log messages. The fields themselves stay readable.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(redacted)"


class Board(StrEnum):
    """Boards that authenticate as a device. The web demo is not one of them."""

    T25S = "t25s"
    SIM = "sim"


@dataclass(frozen=True, slots=True, repr=False)
class Scope(Redacted):
    """What admission resolved. Bind sessions, grants and resume records to the whole value.

    `epoch` is the revocation boundary: it grows whenever the principal is revoked or resolves
    differently. A scope from before the boundary therefore never equals a later one, even if the
    same device and household come back (ADM-6, RES-2). Epochs are local to one process.
    """

    principal: str
    device: str
    household: str
    epoch: int


@dataclass(frozen=True, slots=True, repr=False)
class _DeviceBound(Redacted):
    scope: Scope
    features: frozenset[str]


@dataclass(frozen=True, slots=True, repr=False)
class RobotPrincipal(_DeviceBound):
    """A physical robot."""

    board = Board.T25S


@dataclass(frozen=True, slots=True, repr=False)
class SimPrincipal(_DeviceBound):
    """A simulated robot. A separate type, so that real effects can require a RobotPrincipal."""

    board = Board.SIM


DevicePrincipal = RobotPrincipal | SimPrincipal


@dataclass(frozen=True, slots=True, eq=False)
class DemoPrincipal:
    """An anonymous web visitor, equal only to itself. It has no scope and no features, so nothing
    can be bound to it."""

    board = "web"
