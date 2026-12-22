"""The record of one measured abort and the rules that judge it. No payloads, no identity."""

from dataclasses import dataclass

from mikrobi.sessions.core.writer import ABORT_US, PASS_US

UNKNOWN = "unknown"
# After a transport abort: its connection loss, the wake of whoever waited on it and one spare.
TEARDOWN_US = 3 * PASS_US
type Observed = int | str


def _late(step: str, us: int | None) -> list[str]:
    if us is None:
        return [f"{step} never happened"]
    if us < 0:
        return [f"{step} {-us} us before the receipt"]
    return [f"{step} after {us} us"] if us > ABORT_US else []


@dataclass(frozen=True, slots=True)
class Stop:
    """One provider class. `claimed_us` is the trace marker, `dispatched_us` the witness."""

    provider: str
    claimed_us: int | None
    dispatched_us: int | None
    exited_us: int | None
    acknowledged: Observed = UNKNOWN
    completed: Observed = UNKNOWN
    operation: str | None = None

    @property
    def failures(self) -> list[str]:
        found = [
            *_late(f"{self.provider} dispatch marker", self.claimed_us),
            *_late(f"{self.provider} dispatch", self.dispatched_us),
            *_late(f"{self.provider} worker exit", self.exited_us),
        ]
        if (
            self.claimed_us is not None
            and self.dispatched_us is not None
            and self.dispatched_us > self.claimed_us
        ):
            found.append(f"{self.provider} hook claimed its dispatch too early")
        return found


@dataclass(frozen=True, slots=True)
class Report:
    """All times in us from local receipt. None means that it never happened."""

    # From the receipt to the return of the last hook, or of the trigger if that is later.
    blocked_us: int
    fenced_us: int | None
    dropped_us: int | None
    joined_us: int | None
    # The cancel or cancelled was committed, or the transport was aborted.
    settled_us: int | None
    # A write that such an abort interrupted has ended too.
    released_us: int | None
    # From a transport abort to the end of the last write and read on it. 0 without one.
    teardown_us: int | None
    # The first of the censuses that found no local work, up to the last one after 1 s.
    quiet_us: int | None
    # Frames and results of the turn that got out, and those that were refused.
    stale: int
    refused: int
    # Most service-owned name lookups at once after the limit. Accepted, but threads survive.
    lookups: int
    reclaimed: Observed
    stops: tuple[Stop, ...]

    @property
    def failures(self) -> tuple[str, ...]:
        found = [
            *_late("fence", self.fenced_us),
            *_late("output drop", self.dropped_us),
            *_late("turn join", self.joined_us),
            *_late("control write or transport abort", self.settled_us),
            *_late("blocked write end", self.released_us),
            *_late("local quiescence", self.quiet_us),
        ]
        if self.teardown_us is None:
            found.append("aborted socket never released")
        elif self.teardown_us > TEARDOWN_US:
            found.append(f"aborted socket released after {self.teardown_us} us")
        if self.blocked_us > PASS_US:
            found.append(f"abort step blocked the loop for {self.blocked_us} us")
        if self.stale:
            found.append(f"{self.stale} stale publications")
        for stop in self.stops:
            found += stop.failures
        return tuple(found)

    @property
    def accepted(self) -> tuple[str, ...]:
        """What outlived the turn by ruling. Show it next to a pass, which does not cover it."""
        return (
            (f"{self.lookups} service-owned name lookups outlived the turn",)
            if self.lookups
            else ()
        )

    @property
    def uncertain(self) -> tuple[str, ...]:
        """Operations that may have taken effect. Their owner reads them back by ID."""
        return tuple(
            stop.operation
            for stop in self.stops
            if stop.operation is not None and stop.completed == UNKNOWN
        )
