"""What survives a session: acknowledged text and durable job revisions, nothing else."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from mikrobi.identity.principals import Redacted, Scope

WINDOW_US = 60_000_000
MAX_TURNS = 24
MAX_BYTES = 32_768
# A device that retries at the shortest delay of 0.5 s makes at most 120 in the window.
MAX_RECORDS = 128


@dataclass(frozen=True, slots=True, repr=False)
class Exchange(Redacted):
    """The text of one turn: what was recognized and what the speaker really got."""

    heard: str
    spoken: str
    beside: int = 0
    """So many characters at the end of `spoken` tell of a device (SV-032)."""

    @property
    def own(self) -> str:
        return self.spoken[: len(self.spoken) - self.beside].rstrip()

    @property
    def size(self) -> int:
        return len(self.heard.encode()) + len(self.spoken.encode())


type Context = tuple[Exchange, ...]
# None is a turn whose text could not be kept.
type Turns = tuple[tuple[int, Exchange | None], ...]


BLANK = Exchange("", "")


def blank(context: Context) -> Context:
    """The conversation goes on, but nobody knows any more what was said."""
    return tuple(BLANK for _ in context)


def fitting(entries: list[Exchange | None]) -> int:
    """How many of the last entries are inside both limits. A gap counts as an empty one."""
    size = 0
    for count, entry in enumerate(reversed(entries)):
        size += entry.size if entry else 0
        if count == MAX_TURNS or size > MAX_BYTES:
            return count
    return len(entries)


def newest(entries: Iterable[Exchange | None]) -> Context:
    """The longest gapless run up to the last entry inside both limits."""
    run: list[Exchange] = []
    for entry in entries:
        if entry is None:
            run.clear()
        else:
            run.append(entry)
    return tuple(run[len(run) - fitting([*run]) :])


class Activity(Protocol):
    """One conversation of the dialogue. It outlives its end unchanged."""

    @property
    def idle_us(self) -> int | None:
        """How long nobody has spoken in it. None if nobody ever has."""


class Offer(Protocol):
    """The validated `resume` object of a hello."""

    @property
    def sid(self) -> str:
        """The session that the device last had."""

    @property
    def turn(self) -> int:
        """The latest turn whose end the device saw."""

    @property
    def jobs(self) -> tuple[tuple[str, int], ...]:
        """The job revisions that the device holds."""


@dataclass(frozen=True, slots=True, repr=False)
class Record(Redacted):
    """RES-1. `turns` are the session's own, all at or below `settled`.

    From a turn in `marks` on, an offer gets nothing from before that turn. A lower offer
    does not know of the mark. Each mark has the time at which the conversation that ended
    there was last active, and `active_us` is that of the last one.
    """

    scope: Scope
    settled: int
    ended_us: int
    active_us: int
    inherited: Context
    turns: Turns
    marks: Mapping[int, int]

    def blank(self) -> "Record":
        return Record(
            self.scope,
            self.settled,
            self.ended_us,
            self.active_us,
            blank(self.inherited),
            tuple((number, text and BLANK) for number, text in self.turns),
            self.marks,
        )

    def restore(self, turn: int) -> tuple[Context, int]:
        """RES-3: exactly the turns up to the offered one, after what the session resumed.

        With them the time at which their conversation was last active.
        """
        start = max((mark for mark in self.marks if mark <= turn), default=0)
        texts = (text for number, text in self.turns if start <= number <= turn)
        end = min((mark for mark in self.marks if mark > turn), default=None)
        active_us = self.active_us if end is None else self.marks[end]
        return newest((*(() if start else self.inherited), *texts)), active_us


class Records:
    """Inv: insertion order is end order. At most MAX_RECORDS per principal."""

    def __init__(self) -> None:
        self._by_sid: dict[str, Record] = {}

    def __contains__(self, sid: str) -> bool:
        return sid in self._by_sid

    def __len__(self) -> int:
        return len(self._by_sid)

    @property
    def oldest_us(self) -> int | None:
        return next((record.ended_us for record in self._by_sid.values()), None)

    def add(self, sid: str, record: Record) -> None:
        """Pre: a sid without a record. The oldest one of the same principal makes room."""
        principal = record.scope.principal
        same = [s for s, old in self._by_sid.items() if old.scope.principal == principal]
        for oldest in same[: max(0, len(same) + 1 - MAX_RECORDS)]:
            del self._by_sid[oldest]
        self._by_sid[sid] = record

    def forget(self, dead: Callable[[Record], bool]) -> None:
        self._by_sid = {sid: old for sid, old in self._by_sid.items() if not dead(old)}

    def blank(self, ours: Callable[[Scope], bool]) -> None:
        self._by_sid = {
            sid: old.blank() if ours(old.scope) else old for sid, old in self._by_sid.items()
        }

    def expire(self, now: int) -> None:
        self.forget(lambda record: now - record.ended_us > WINDOW_US)

    def find(self, scope: Scope, offer: Offer, now: int) -> tuple[Context, int] | None:
        """RES-2. None for any rejected offer, without a reason and without an effect."""
        record = self._by_sid.get(offer.sid)
        if (
            record is None
            or record.scope != scope
            or now - record.ended_us > WINDOW_US
            or type(offer.turn) is not int
            or not 0 <= offer.turn <= record.settled
        ):
            return None
        return record.restore(offer.turn)


class DurableJobs(Protocol):
    """The job store. It alone advances a revision (J1)."""

    def revisions(self, scope: Scope) -> Mapping[str, int]:
        """The latest S revision of every job that is retained for exactly this scope.

        Terminal states count too. A job that was cancelled while the device was away has a
        higher revision, and without it the device continues the old assignment.
        """


@dataclass(frozen=True, slots=True, repr=False)
class JobPlan(Redacted):
    """After a reconnect. `deliver` is resent (J3), `readback` needs job.status first (J2)."""

    deliver: tuple[tuple[str, int], ...]
    readback: tuple[str, ...]


def plan_jobs(durable: Mapping[str, int], acknowledged: Mapping[str, int]) -> JobPlan:
    """Offered IDs that this scope does not have are ignored, without telling the device.

    An equal revision is resent as well. The device may hold other content under the same
    number, and only its answer to the resent assignment shows that.
    """
    deliver, readback = [], []
    for job, revision in durable.items():
        seen = acknowledged.get(job, -1)
        if seen > revision:
            readback.append(job)
        else:
            deliver.append((job, revision))
    return JobPlan(tuple(deliver), tuple(readback))
