"""One live socket per principal. The older one provably ends before the next is admitted."""

from asyncio import Event
from collections.abc import Callable
from json import loads
from typing import Protocol

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal, Scope
from mikrobi.metrics.trace import Trace
from mikrobi.sessions.core.ports import Clock, Effect, Frame, Socket, wait_until
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.resume.records import (
    BLANK,
    MAX_BYTES,
    WINDOW_US,
    Activity,
    Context,
    DurableJobs,
    Exchange,
    JobPlan,
    Offer,
    Record,
    Records,
    blank,
    fitting,
    plan_jobs,
)
from mikrobi.sessions.resume.telemetry import Health, Media, Report, Telemetry

REPLACED = 1008
ENDS_TURN = frozenset({"turn_end", "cancel", "cancelled"})


class Connection(Protocol):
    """The SV-019 handshake. check() closes a socket that lost its admission."""

    admission: Admission

    def check(self) -> bool:
        """False once this connection is over, forever."""


def _control(frame: Frame) -> dict[str, object]:
    """The server's own output. Anything that is no JSON object is of no interest here."""
    if isinstance(frame, bytes):
        return {}
    try:
        message = loads(frame)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


class Owner:
    """States: claimed -> open (hello_ack committed) -> ended. Ended is terminal.

    Inv: every method of an ended owner has no effect. The gate shuts before any other step
    of the end, so a callback that arrives in between already finds a dead owner.
    """

    def __init__(self, owners: "Owners", connection: Connection, scope: Scope, number: int) -> None:
        self.scope = scope
        self.connection = connection
        self._code: int | None = None
        self._owners = owners
        self._session: Session | None = None
        self._guard: _Guard | None = None
        self._sid: str | None = None
        self._settled = 0
        self._offer: Offer | None = None
        self._inherited: Context | None = None
        self._carried: Context = ()
        self._confirmed = False
        self._turns: dict[int, Exchange | None] = {}
        # Of `_turns`: a conversation ended there that was last active at this time.
        self._marks: dict[int, int] = {}
        self._present: Callable[[], Activity | None] = lambda: None
        self._activity: Activity | None = None  # Of the conversation since the last mark.
        self._active_us = 0  # Of the inherited one, for as long as there is no activity.
        self._writable = 1  # The lowest turn that still takes text.
        self._telemetry = Telemetry(number)

    def __enter__(self) -> "Owner":
        return self

    def __exit__(self, *_: object) -> None:
        try:
            self._end(1000)
        finally:
            self._owners._leave(self)

    @property
    def ended(self) -> bool:
        return self._code is not None

    @property
    def current(self) -> bool:
        """Also false between a newer admission and the claim that ends this owner."""
        return not self.ended and self._owners._is_current(self.connection.admission)

    @property
    def open(self) -> bool:
        return self._sid is not None and self.current

    def guard(self, transport: Socket) -> Socket:
        """Wrap the transport once. An owner that has already ended aborts it here."""
        if self._guard is not None:
            raise RuntimeError("the transport is already guarded")
        self._guard = _Guard(self, transport)
        if self._code is not None:
            self._guard.shut(self._code)
        return self._guard

    def bind(self, session: Session) -> None:
        """Pre: open, before session.open(). The end of this owner then fences the session."""
        if self._session is not None or not self.open:
            raise RuntimeError("no session can be bound")
        self._session = session

    @property
    def context(self) -> Context:
        """What this session resumed, oldest first. Empty for a fresh or expired one."""
        return self._inherited or () if self.open else ()

    @property
    def idle_us(self) -> int:
        """How long nobody has spoken in the conversation of `context`."""
        now = self._owners._clock.now
        return now - self._last_active(now)

    def follow(self, present: Callable[[], Activity]) -> None:
        """Pre: before the first turn. `present` gives the activity of the live conversation.

        The record is dated from it. It may already be a new one while a turn is not over.
        """
        self._present = present
        self._activity = present()

    def confirm(self) -> bool:
        """RES-3. True only for the message that proves the acknowledgement."""
        if not self.open or self._confirmed:
            return False
        if self._session is None:
            raise RuntimeError("bind the session before its first message")
        self._confirmed = True
        if self._inherited is not None:
            self._owners._spend(self.scope)
        return True

    def remember(self, turn: int, exchange: Exchange) -> bool:
        """Keep or correct the latest turn. False for a stale turn, too much text or the end.

        Too much text leaves a gap, and nothing from before a gap is restored after it.
        """
        if not self.open or turn < self._writable:
            return False
        kept = exchange if exchange.size <= MAX_BYTES else None
        self._put(turn, kept)
        return kept is not None

    def end_conversation(self, turn: int, *, farewell: bool) -> bool:
        """An offer of this turn or a later one gets nothing from before it. False if stale.

        A farewell belongs to the old conversation, so its own turn has no text, now or later.
        Otherwise the new one starts with this turn. A lower offer is not affected (RES-3).
        """
        if not self.open or turn < self._writable:
            return False
        self._marks.setdefault(turn, self._last_active(self._owners._clock.now))
        self._activity = self._present()
        self._put(turn, None if farewell else self._turns.get(turn))
        self._writable = turn + farewell
        return True

    def forget(self) -> None:
        """Blank all text so far, whichever turn an offer names. Also after the end.

        The turns themselves stay, so the conversation can be resumed without its text.
        """
        self._turns = {number: text and BLANK for number, text in self._turns.items()}
        self._carried = blank(self._carried)
        if self._inherited is not None:
            self._inherited = blank(self._inherited)
        self._owners._records.blank(lambda scope: scope == self.scope)

    def jobs(self, store: DurableJobs) -> JobPlan:
        """Compare with the offer only if it was accepted, otherwise rediscover everything."""
        if not self.open:
            return JobPlan((), ())
        resumed = self._offer if self._inherited is not None else None
        known = dict(resumed.jobs) if resumed else {}
        return plan_jobs(store.revisions(self.scope), known)

    def health(self, uptime_ms: object, counters: object) -> Health | None:
        return self._telemetry.health(uptime_ms, counters) if self.open else None

    def timing(
        self, turn: object, retired: int, marks: object, media: Media | None = None
    ) -> Report | None:
        return self._telemetry.timing(turn, retired, marks, media) if self.open else None

    def server_record(self, turn: int, trace: Trace, media: Media | None = None) -> Report:
        """Also after the end, since an abort finishes its trace later."""
        return self._telemetry.server_record(turn, trace, media)

    def _put(self, turn: int, text: Exchange | None) -> None:
        """Pre: no later turn is stored. The oldest text makes room, and its marks go with it."""
        # The unfinished turn must not push acknowledged text out, so it is not counted yet.
        older = [(number, old) for number, old in self._turns.items() if number < turn]
        dropped = len(older) - fitting([old for _, old in older])
        if dropped:
            self._carried = ()
        self._turns = dict(older[dropped:]) | {turn: text}
        self._marks = {mark: at for mark, at in self._marks.items() if mark in self._turns}
        self._writable = turn

    def _look_up(self, offer: Offer) -> bool:
        if self._sid is not None or not self.current:
            return False
        self._offer = offer
        found = self._owners._find(self.scope, offer)
        self._inherited, self._active_us = found or (None, 0)
        self._carried = self._inherited or ()
        return self._inherited is not None

    def _may_send(self, message: dict[str, object]) -> bool:
        if not self.current:
            return False
        if message.get("type") != "hello_ack":
            return True
        # SES-1: one acknowledgement per socket, and never a name that is in use.
        sid = message.get("sid")
        return self._sid is None and isinstance(sid, str) and not self._owners._known(sid)

    def _took(self, message: dict[str, object]) -> None:
        """The transport took the frame, so from now on the device can know it (RES-1)."""
        kind, sid, turn = message.get("type"), message.get("sid"), message.get("turn")
        if kind == "hello_ack" and isinstance(sid, str):
            self._sid = sid
        elif kind in ENDS_TURN and sid == self._sid and type(turn) is int:
            self._settled = max(self._settled, turn)

    def _last_active(self, now: int) -> int:
        """Of the conversation that the kept text belongs to. Without any voice it is now."""
        idle_us = self._activity.idle_us if self._activity else None
        if idle_us is not None:
            return now - idle_us
        return self._active_us if self._inherited else now

    def _record(self, now: int) -> tuple[str, Record] | None:
        if self._sid is None:
            return None
        turns = tuple((n, text) for n, text in self._turns.items() if n <= self._settled)
        times = now, self._last_active(now)
        return self._sid, Record(
            self.scope, self._settled, *times, self._carried, turns, self._marks
        )

    def _end(self, code: int) -> None:
        """SES-3 in one step. Each part runs even if the one before it raises."""
        if self.ended:
            return
        self._code = code
        self._owners._keep(self)
        try:
            if code == REPLACED:
                self.connection.check()  # Its `finish` may still write the policy error.
        finally:
            try:
                if self._session is not None:
                    self._session.close(code)
            finally:
                if self._guard is not None:
                    self._guard.shut(code)

    def _is_over(self) -> bool:
        """Ask the other owners of the socket. Neither may still consider itself live."""
        session = self._session is not None and self._session.check()
        return self.ended and not session and not self.connection.check()


class _Guard:
    """The only path to the transport. It outlives no owner and reports what was taken."""

    def __init__(self, owner: Owner, transport: Socket) -> None:
        self._owner = owner
        self._transport = transport
        self._shut = False

    async def receive(self) -> Frame:
        if self._owner.ended:
            raise EOFError
        try:
            frame = await self._transport.receive()
        except Exception:
            self._owner._end(1000)
            raise
        if self._owner.ended:
            raise EOFError
        return frame

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        message = _control(frame)

        def gate() -> bool:
            return self._owner._may_send(message) and allowed()

        def took() -> None:
            # First, because the session may close itself while it handles the commitment.
            self._owner._took(message)
            committed()

        if not gate():
            raise ConnectionError
        await self._transport.send(frame, gate, took)

    def abort(self, code: int) -> None:
        self._owner._end(code)
        self.shut(code)

    def shut(self, code: int) -> None:
        if not self._shut:
            self._shut = True
            self._transport.abort(code)


class Owners:
    """The registry. See the package contract for its rules."""

    def __init__(
        self,
        clock: Clock,
        is_current: Callable[[Admission], bool],
        holds: Callable[[Scope], bool],
    ) -> None:
        """Pass AccessControl.is_current and Directory.holds."""
        self._clock = clock
        self._is_current = is_current
        self._holds = holds
        self._live: dict[str, Owner] = {}
        self._records = Records()
        self._added = Event()
        self._count = 0

    @property
    def stored(self) -> int:
        """How many records exist, for resource checks."""
        return len(self._records)

    def claim(self, connection: Connection) -> Owner | None:
        """End the older socket, then register this one. None if this one is outdated itself."""
        admission = connection.admission
        if isinstance(admission.principal, DemoPrincipal):
            raise ValueError("a demo has no scope to own")
        scope = admission.principal.scope
        older = self._live.get(scope.principal)
        if not self._is_current(admission) or (older and older.connection.admission is admission):
            return None
        if older is not None:
            self._replace(older)
        # The end ran foreign hooks. One of them may have revoked or replaced this admission.
        if not self._is_current(admission) or scope.principal in self._live:
            return None
        self._forget_void()
        self._count += 1
        owner = Owner(self, connection, scope, self._count)
        self._live[scope.principal] = owner
        return owner

    def check(self) -> None:
        """End every owner whose admission is void. One failure does not spare the others."""
        failure: Exception | None = None
        for owner in tuple(self._live.values()):
            if not self._is_current(owner.connection.admission):
                try:
                    self._replace(owner)
                except Exception as error:
                    failure = error
        self._forget_void()
        if failure is not None:
            raise failure

    def forget(self, ours: Callable[[Scope], bool]) -> None:
        """Owner.forget() for all these scopes, also if nobody is connected."""
        for owner in self._live.values():
            if ours(owner.scope):
                owner.forget()
        self._records.blank(ours)

    def lookup(self, scope: Scope, offer: Offer) -> bool:
        """The SV-019 port. Only the owner that claimed the scope can resume in it."""
        owner = self._live.get(scope.principal)
        return owner is not None and owner.scope == scope and owner._look_up(offer)

    async def expire(self) -> None:
        """Erase each record right after its window, also if nobody connects again."""
        while True:
            await self._added.wait()
            self._added.clear()
            while (oldest := self._records.oldest_us) is not None:
                await wait_until(self._clock, oldest + WINDOW_US + 1)
                self._records.expire(self._clock.now)

    def _replace(self, older: Owner) -> None:
        older._end(REPLACED)
        if not older._is_over():
            raise RuntimeError("the older session did not end")
        self._leave(older)

    def _leave(self, owner: Owner) -> None:
        if self._live.get(owner.scope.principal) is owner:
            del self._live[owner.scope.principal]

    def _forget_void(self) -> None:
        self._records.forget(lambda record: not self._holds(record.scope))

    def _known(self, sid: str) -> bool:
        return sid in self._records or any(o._sid == sid for o in self._live.values())

    def _find(self, scope: Scope, offer: Offer) -> tuple[Context, int] | None:
        return self._records.find(scope, offer, self._clock.now)

    def _spend(self, scope: Scope) -> None:
        self._records.forget(lambda record: record.scope == scope)

    def _keep(self, owner: Owner) -> None:
        now = self._clock.now
        self._records.expire(now)
        kept = owner._record(now)
        if kept is not None and self._holds(owner.scope):
            self._records.add(*kept)
            self._added.set()
