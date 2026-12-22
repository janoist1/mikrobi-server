"""Measure one abort from below and beside the session, never by its word alone."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from mikrobi.metrics.trace import PROVIDERS, Trace
from mikrobi.providers.cancel.report import TEARDOWN_US, UNKNOWN, Observed, Report, Stop
from mikrobi.sessions.core.ports import Clock, Effect, Frame, Socket, wait_until
from mikrobi.sessions.core.session import REMOTE_US, Session
from mikrobi.sessions.core.writer import ABORT_US, PASS_US, WAKE_MARGIN_US

# The first census still ends inside the limit after a late wake, with one ready pass to spare.
CENSUS_US = ABORT_US - WAKE_MARGIN_US - 2 * PASS_US
SAMPLE_US = 1_000


class Traffic(Enum):
    TURN = "turn"
    SESSION = "session"
    ANNOUNCEMENT = "announcement"
    """The cancel or cancelled of the aborted turn."""


@dataclass(frozen=True, slots=True)
class Census:
    """Local work outside the session at one moment. See the package contract."""

    work: int
    lookups: int = 0


class Witness(Protocol):
    """Evidence of one provider class in one turn. Clock times, None until it happens."""

    @property
    def dispatched(self) -> int | None:
        """The cancel left this process: transport aborted, link closed or child killed."""

    @property
    def exited(self) -> int | None:
        """The last local task, thread, process or connection of the request ended."""

    @property
    def operation(self) -> str | None:
        """Opaque ID under which an external effect can be read back, if there is one."""


class Qualification:
    """A pass-through Socket that also judges aborts. See the package contract."""

    def __init__(
        self,
        clock: Clock,
        socket: Socket,
        classify: Callable[[Frame], Traffic],
        census: Callable[[], Census],
    ) -> None:
        self._clock = clock
        self._socket = socket
        self._classify = classify
        self._census = census
        self._trace: Trace | None = None
        self._start: int | None = None
        self._settled: int | None = None
        self._stale = 0
        self._reads = self._writes = 0
        self._read = self._wrote = 0
        self._aborted: int | None = None
        self._settled_by_abort = False

    async def receive(self) -> Frame:
        self._reads += 1
        try:
            return await self._socket.receive()
        finally:
            self._reads -= 1
            self._read = self._clock.now

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        def taken() -> None:
            self._commit(self._classify(frame))
            committed()

        self._writes += 1
        try:
            await self._socket.send(frame, allowed, taken)
        finally:
            self._writes -= 1
            self._wrote = self._clock.now

    def abort(self, code: int) -> None:
        if self._aborted is None:
            self._aborted = self._clock.now
            self._settled_by_abort = self._settled is None
        self._settle()
        self._socket.abort(code)

    def consumer[**P](self, publish: Callable[P, bool]) -> Callable[P, bool]:
        """Wrap whatever takes provider results past the session, to count late ones.

        `publish` returns whether it took the result. A refused one did not get out.
        """

        def counted(*args: P.args, **kwargs: P.kwargs) -> bool:
            late = self._after_receipt()
            taken = publish(*args, **kwargs)
            self._stale += late and taken
            return taken

        return counted

    def _after_receipt(self) -> bool:
        return self._trace is not None and (
            self._start is not None or self._trace.markers.get("server_abort_received") is not None
        )

    def _commit(self, traffic: Traffic) -> None:
        if traffic is Traffic.TURN:
            self._stale += self._after_receipt()
        elif traffic is Traffic.ANNOUNCEMENT:
            self._settle()

    def _settle(self) -> None:
        if self._after_receipt() and self._settled is None:
            self._settled = self._clock.now

    async def measure(
        self,
        session: Session,
        witnesses: Mapping[str, Witness],
        trigger: Callable[[], object] | None = None,
    ) -> Report:
        """Abort through `trigger`, or wait until the turn aborts itself."""
        if not set(witnesses) <= set(PROVIDERS):
            raise ValueError("unknown provider class")
        self._trace = trace = session.trace
        if self._received(trace) is not None or self._aborted is not None:
            raise RuntimeError("the turn is already aborted")
        self._start = self._settled = None
        self._stale = 0
        try:
            if trigger is None:
                start, blocked = await self._detected(trace), 0
            else:
                self._start = start = self._clock.now
                trigger()
                blocked = self._clock.now - start
                if self._received(trace) is None:
                    raise RuntimeError("no abort to measure")
            quiet, lookups = await self._watch(start)
            stops = self._stops(trace, witnesses, start, own=trigger is None)
            return self._report(trace, start, blocked, quiet, lookups, stops)
        finally:
            self._trace = self._start = None

    def _received(self, trace: Trace) -> int | None:
        return trace.markers.get("server_abort_received")

    async def _detected(self, trace: Trace) -> int:
        while (stamp := self._received(trace)) is None:
            await self._clock.delay(SAMPLE_US)
        return stamp - 1

    async def _watch(self, start: int) -> tuple[int | None, int]:
        """Take the census again and again, so that work that starts late is found too."""
        at, end, quiet, lookups = start + CENSUS_US, start + REMOTE_US, None, 0
        while True:
            await wait_until(self._clock, at)
            census, now = self._census(), self._clock.now
            if census.work:
                quiet = None
            elif quiet is None:
                quiet = now - start
            if now >= start + ABORT_US:
                lookups = max(lookups, census.lookups)
            if now >= end and not self._tearing_down(now):
                return quiet, lookups
            at = now + SAMPLE_US if now >= end else min(now + SAMPLE_US, end)

    def _tearing_down(self, now: int) -> bool:
        """The peer's own 1 s limit can abort the socket right before the last census."""
        busy = self._reads or self._writes
        return bool(busy) and self._aborted is not None and now <= self._aborted + TEARDOWN_US

    def _stops(
        self, trace: Trace, witnesses: Mapping[str, Witness], start: int, *, own: bool
    ) -> tuple[Stop, ...]:
        def seen(at: int | None) -> int | None:
            if at is None:
                return None
            # An adapter that fails its turn may cut the request first, in the same step.
            return 0 if own and 0 < start - at <= PASS_US else at - start

        def stop(provider: str) -> Stop:
            witness = witnesses.get(provider)
            prefix = f"server_{provider}_cancel_"
            return Stop(
                provider,
                _since(trace, prefix + "dispatched", start),
                seen(witness.dispatched) if witness else None,
                seen(witness.exited) if witness else None,
                _exposed(trace, prefix + "acknowledged", start),
                _exposed(trace, prefix + "completed", start),
                witness.operation if witness else None,
            )

        # Any marker of a class makes it applicable, also a null one and one without a witness.
        marked = {name for name in PROVIDERS for m in trace.markers if _of(name, m)}
        return tuple(stop(name) for name in PROVIDERS if name in marked or name in witnesses)

    def _report(
        self,
        trace: Trace,
        start: int,
        blocked: int,
        quiet: int | None,
        lookups: int,
        stops: tuple[Stop, ...],
    ) -> Report:
        settled, released = self._settled, self._settled
        teardown: int | None = 0
        if self._aborted is not None:
            ended = max(self._aborted, self._read, self._wrote)
            teardown = None if self._reads or self._writes else ended - self._aborted
            # Only if the abort is the settlement did the write have to end inside the limit.
            # Otherwise the announcement is out and its drain had a window of its own.
            if self._settled_by_abort:
                released = None if self._writes else max(self._aborted, self._wrote)
        return Report(
            blocked_us=max(blocked, *(stop.claimed_us or 0 for stop in stops), 0),
            fenced_us=_since(trace, "server_abort_turn_fenced", start),
            dropped_us=_since(trace, "server_abort_output_dropped", start),
            joined_us=_since(trace, "server_abort_local_work_stopped", start),
            settled_us=None if settled is None else settled - start,
            released_us=None if released is None else released - start,
            teardown_us=teardown,
            quiet_us=quiet,
            stale=self._stale,
            refused=trace.counters.get("stale_outputs", 0) + trace.counters.get("stale_effects", 0),
            lookups=lookups,
            reclaimed=_exposed(trace, "server_workers_reclaimed", start),
            stops=stops,
        )


def _of(provider: str, marker: str) -> bool:
    return marker.startswith(f"server_{provider}_cancel_")


def _since(trace: Trace, name: str, start: int) -> int | None:
    stamp = trace.markers.get(name)
    # A marker is its clock time plus one.
    return None if stamp is None else stamp - 1 - start


def _exposed(trace: Trace, name: str, start: int) -> Observed:
    us = _since(trace, name, start)
    return UNKNOWN if us is None else us
