"""Owner inputs, handles and outcomes."""

from dataclasses import dataclass
from enum import StrEnum

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Redacted


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Peer(Redacted):
    """One connected device. `advertised` comes from the device, `allowed` from its policy."""

    admission: Admission
    sid: str
    negotiated: frozenset[str] = frozenset()
    advertised: frozenset[str] = frozenset()
    allowed: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Ticket:
    """Names a reservation. It grants nothing without the peer that made it."""

    id: str
    deadline_ms: int


class Code(StrEnum):
    OK = "ok"
    ACCEPTED = "accepted"
    FAILED = "failed"
    UNKNOWN = "unknown"
    PENDING = "pending"
    DENIED = "denied"
    INVALID = "invalid"
    BUSY = "busy"


@dataclass(frozen=True, slots=True, repr=False)
class Result(Redacted):
    """`data` is the JSON text of the validated members, None if there are none."""

    status: Code
    data: str | None = None
    refusal: Code | None = None
    """Why the device did not run a call that has FAILED, if it said so."""
