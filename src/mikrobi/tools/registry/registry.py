"""Single-owner SIM registry. See package contract for ownership and loop obligations."""

from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Redacted, Scope, SimPrincipal

from .types import Call, Code, Peer, Result, Status, Ticket, Volume, Worker
from .wire import completion, opaque, proposal

CAPACITY = 64
RETENTION_MS = 900_000


@dataclass(slots=True, repr=False)
class _Entry(Redacted):
    ticket: Ticket
    peer: Peer
    readback_for: str | None
    claimed: bool = False
    withdrawn: bool = False
    result: Result | None = None
    needs_readback: bool = False
    retain_until: int = 0

    def settle(self, result: Result, now: int) -> None:
        """First terminal transition wins, including against reentrant worker failures."""
        if self.result is None:
            self.result = result
            self.needs_readback = result.status is Code.UNKNOWN
            self.retain_until = now + RETENTION_MS

    def lose_answer(self, now: int) -> None:
        ambiguous = self.claimed and isinstance(self.ticket.call.method, Volume)
        self.settle(Result(Code.UNKNOWN if ambiguous else Code.FAILED), now)


class Registry:
    def __init__(
        self,
        owner: Scope,
        now_ms: Callable[[], int],
        current: Callable[[Peer], bool],
        *,
        status: Worker | None = None,
        volume: Worker | None = None,
    ) -> None:
        if type(owner) is not Scope or not all(
            type(field) is str and field
            for field in (owner.principal, owner.household, owner.device)
        ):
            raise ValueError("device scope required")
        self._owner = owner
        self._now = now_ms
        self._current = current
        self._workers = {"status": status, "volume": volume}
        self._entries: dict[str, _Entry] = {}
        self._serial = 0

    def _allowed(self, peer: Peer, name: str) -> bool:
        if type(peer) is not Peer or type(peer.admission) is not Admission:
            return False
        principal = peer.admission.principal
        return (
            type(principal) is SimPrincipal
            and principal.scope == self._owner
            and "tools" in principal.features
            and "tools" in peer.negotiated
            and opaque(peer.sid)
            and type(name) is str
            and self._workers.get(name) is not None
            and name in peer.allowed
            and name in peer.advertised
            and self._current(peer)
        )

    def reserve(
        self,
        peer: Peer,
        name: str,
        args: bytes,
        ttl_ms: int,
        *,
        retry_id: str | None = None,
        readback_for: str | None = None,
    ) -> Ticket | Result:
        """New IDs come only from this owner. An absent retry key is never a new intent."""
        now = self._now()
        if not self._allowed(peer, name):
            return Result(Code.DENIED)
        method = proposal(name, args)
        if method is None or type(ttl_ms) is not int or not 1 <= ttl_ms <= 30000:
            return Result(Code.INVALID)
        self.expire()
        if readback_for is not None and (
            retry_id is not None
            or not isinstance(method, Status)
            or not self.needs_readback(peer, readback_for)
        ):
            return Result(Code.INVALID)
        if retry_id is not None:
            entry = self._entries.get(retry_id) if opaque(retry_id) else None
            if entry is None or isinstance(method, Status):
                return Result(Code.INVALID)
            call = entry.ticket.call
            if (call.method, call.ttl_ms) != (method, ttl_ms):
                return Result(Code.INVALID)
            return entry.result or Result(Code.PENDING)

        # Reads have separate space so a full ledger cannot block reconciliation.
        if (
            sum(type(e.ticket.call.method) is type(method) for e in self._entries.values())
            >= CAPACITY
        ):
            return Result(Code.BUSY)
        if self._serial >= 10**64 - 1:
            return Result(Code.BUSY)
        self._serial += 1
        call = Call(peer.sid, str(self._serial), method, ttl_ms)
        ticket = Ticket(call, now + ttl_ms)
        self._entries[call.id] = _Entry(ticket, peer, readback_for)
        return ticket

    def _find(self, ticket: Ticket) -> _Entry | None:
        self.expire()
        entry = self._entries.get(ticket.call.id)
        return entry if entry and entry.ticket is ticket else None

    def dispatch(self, ticket: Ticket) -> bool:
        """The claim precedes handoff, even if a double calls back in the same step."""
        entry = self._find(ticket)
        if not entry or entry.result or entry.claimed:
            return False
        name = ticket.call.method.name
        worker = self._workers[name]
        if worker is None or not self._allowed(entry.peer, name):
            entry.lose_answer(self._now())
            return False
        if entry.readback_for and not self.needs_readback(entry.peer, entry.readback_for):
            entry.lose_answer(self._now())
            return False
        if self._now() >= ticket.deadline_ms:
            entry.lose_answer(self._now())
            return False
        entry.claimed = True
        try:
            worker(ticket, lambda raw: self._finish(ticket, raw))
        except Exception:
            # Handoff may already have taken effect. Never expose worker diagnostics.
            entry.lose_answer(self._now())
        return True

    def _finish(self, ticket: Ticket, raw: bytes) -> None:
        entry = self._find(ticket)
        if not entry or entry.result or not entry.claimed:
            return
        answer = completion(ticket.call, raw)
        if answer is None:
            return
        now = self._now()
        if now >= ticket.deadline_ms:
            entry.lose_answer(now)
            return
        entry.settle(answer, now)
        if entry.readback_for and answer.status is Code.OK:
            target = self._entries.get(entry.readback_for)
            if target:
                target.needs_readback = False

    def poll(self, peer: Peer, ticket: Ticket) -> Result:
        """Read results are single-use. Replay mutations by ID across sessions."""
        if not self._allowed(peer, ticket.call.method.name):
            return Result(Code.DENIED)
        entry = self._find(ticket)
        if not entry or entry.peer is not peer or entry.withdrawn:
            return Result(Code.DENIED)
        if entry.result and isinstance(ticket.call.method, Status):
            del self._entries[ticket.call.id]
        return entry.result or Result(Code.PENDING)

    def needs_readback(self, peer: Peer, identifier: str) -> bool:
        if not self._allowed(peer, "volume") or not opaque(identifier):
            return False
        self.expire()
        entry = self._entries.get(identifier)
        return bool(entry and entry.needs_readback)

    def cancel(self, ticket: Ticket) -> None:
        entry = self._find(ticket)
        if entry:
            entry.withdrawn = True
            if isinstance(ticket.call.method, Status):
                del self._entries[ticket.call.id]
            elif not entry.claimed:
                entry.lose_answer(self._now())

    def expire(self) -> None:
        now = self._now()
        for key, entry in list(self._entries.items()):
            if now >= entry.ticket.deadline_ms:
                if isinstance(entry.ticket.call.method, Status):
                    del self._entries[key]
                elif not entry.result:
                    entry.lose_answer(now)
                elif now >= entry.retain_until and not entry.needs_readback:
                    del self._entries[key]

    def restart(self) -> None:
        """Simulated server restart. Forget outstanding reads and never compare boot clocks."""
        now = self._now()
        for key, entry in list(self._entries.items()):
            if isinstance(entry.ticket.call.method, Status):
                del self._entries[key]
            else:
                entry.lose_answer(now)
                entry.withdrawn = True
                entry.retain_until = now + RETENTION_MS
