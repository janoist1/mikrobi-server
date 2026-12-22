"""Typed server inputs and immutable responses. Never log proposals or wire values."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Redacted


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Peer(Redacted):
    admission: Admission
    sid: str
    negotiated: frozenset[str] = frozenset()
    advertised: frozenset[str] = frozenset()
    allowed: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True, repr=False)
class Status(Redacted):
    name = "status"


@dataclass(frozen=True, slots=True, repr=False)
class Volume(Redacted):
    level: int
    name = "volume"


@dataclass(frozen=True, slots=True, repr=False)
class Call(Redacted):
    sid: str
    id: str
    method: Status | Volume
    ttl_ms: int


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Ticket(Redacted):
    call: Call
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
    status: Code
    level: int | None = None
    job_id: str | None = None
    empty_data: bool = False


type Worker = Callable[[Ticket, Callable[[bytes], None]], None]
