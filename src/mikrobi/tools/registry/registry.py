"""Scoped operation ledger. The package docstring is its contract."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Board, DemoPrincipal, Redacted, Scope

from .methods import Method
from .types import Code, Peer, Result, Ticket
from .wire import canonical, encode_call, opaque, parse_args, parse_result

MAX_TTL_MS = 30_000
CAPACITY = 64  # Per device, separately for reads and mutations.
RETENTION_MS = 900_000
READ_KEEP_MS = 30_000  # A read that nobody collects.

type Send = Callable[[Peer, str], bool]


@dataclass(slots=True, eq=False, repr=False)
class _Operation(Redacted):
    ticket: Ticket
    method: Method
    admission: Admission
    scope: Scope
    live: Callable[[], bool]
    body: tuple[str, str, int]
    target: "_Operation | None"
    claimed: bool = False
    result: Result | None = None
    unresolved: bool = False
    keep_until: int = 0

    @property
    def due_ms(self) -> int:
        """The clock counts whole milliseconds, so up to one of them had already passed when
        the TTL was written. The device may use its window in full, hence we close one later.
        """
        return self.ticket.deadline_ms + (1 if self.claimed else 0)

    def settle(self, result: Result, now: int) -> None:
        """The first terminal outcome wins, also over a failure of the handoff that led to it."""
        if self.result is None:
            self.result = result
            self.unresolved = result.status is Code.UNKNOWN
            self.keep_until = now + (RETENTION_MS if self.method.mutates else READ_KEEP_MS)

    def lose(self, now: int) -> None:
        """No definitive answer will come."""
        ambiguous = self.claimed and self.method.mutates
        self.settle(Result(Code.UNKNOWN if ambiguous else Code.FAILED), now)


type _Ledger = dict[str, _Operation]


class Registry:
    def __init__(
        self,
        board: Board,
        run: str,
        methods: Iterable[Method],
        *,
        send: Send,
        current: Callable[[Admission], bool],
        now_ms: Callable[[], int],
    ) -> None:
        methods = tuple(methods)
        self._methods = {method.name: method for method in methods}
        if len(self._methods) != len(methods) or any(
            method.readback not in self._methods for method in methods if method.mutates
        ):
            raise ValueError("a method is registered twice or without its readback")
        self._board = board
        self._send = send
        self._current = current
        self._now = now_ms
        self._ledgers: dict[tuple[str, str], _Ledger] = {}
        self._serial = 0
        self._begin(run)

    def _begin(self, run: str) -> None:
        if not opaque(run) or len(run) > 32:
            raise ValueError("run must be a short identifier")
        self._run = run

    def reserve(
        self,
        peer: Peer,
        name: str,
        args: str,
        ttl_ms: int,
        live: Callable[[], bool],
        *,
        readback_for: str | None = None,
    ) -> Ticket | Result:
        """Record a new intent under a new ID, or refuse it without a trace."""
        checked = self._check(peer, name, args, ttl_ms)
        if isinstance(checked, Result):
            return checked
        scope, method, body = checked
        ledger = self._due(scope)
        target = None
        if readback_for is not None:
            target = ledger.get(readback_for)
            if target is None or not target.unresolved or target.method.readback != name:
                return Result(Code.INVALID)
        same_kind = [op for op in ledger.values() if op.method.mutates == method.mutates]
        blocked = method.mutates and any(
            op.method is method and (op.result is None or op.unresolved) for op in same_kind
        )
        if blocked or len(same_kind) >= CAPACITY:
            return Result(Code.BUSY)
        self._serial += 1
        ticket = Ticket(f"{self._run}-{self._serial}", self._now() + ttl_ms)
        operation = _Operation(ticket, method, peer.admission, scope, live, body, target)
        self._ledgers.setdefault((scope.household, scope.device), ledger)[ticket.id] = operation
        return ticket

    def dispatch(self, peer: Peer, identifier: str) -> bool:
        """Claim, then hand over. True means that the device may act on it."""
        operation = self._own(peer, identifier)
        if operation is None or operation.claimed or operation.result:
            return False
        permitted = self._permitted(peer, operation.method.name) and operation.live()
        now = self._now()
        remaining = operation.ticket.deadline_ms - now
        if not permitted or remaining <= 0:
            operation.lose(now)
            return False
        name, args, _ = operation.body
        call = encode_call(peer.sid, identifier, name, args, remaining)
        operation.claimed = True
        try:
            taken = self._send(peer, call)
        except Exception:  # Part of it may be out. The cause can hold wire text, so drop it.
            operation.lose(self._now())
            return True
        if not taken:
            operation.settle(Result(Code.FAILED), self._now())
        return taken

    def complete(self, peer: Peer, raw: str) -> bool:
        """Offer a `result` control. True if it settled an operation of this very connection."""
        answer = parse_result(raw)
        if answer is None or answer.get("sid") != peer.sid or not self._identify(peer):
            return False
        operation = self._own(peer, str(answer["id"]))
        if operation is None or not operation.claimed or operation.result:
            return False
        outcome = operation.method.outcome(answer)
        if outcome is None:
            return False
        operation.settle(outcome, self._now())
        if operation.target and outcome.status is Code.OK:
            operation.target.unresolved = False
        return True

    def poll(self, peer: Peer, identifier: str) -> Result:
        """The outcome for the live intent that reserved it. A settled read is given out once."""
        if not self._identify(peer):
            return Result(Code.DENIED)
        operation = self._own(peer, identifier)
        if operation is None or not operation.live():
            return Result(Code.DENIED)
        if operation.result and not operation.method.mutates:
            scope = operation.scope
            del self._ledgers[scope.household, scope.device][identifier]
        return operation.result or Result(Code.PENDING)

    def retry(self, peer: Peer, identifier: str, name: str, args: str, ttl_ms: int) -> Result:
        """Ask again for a mutation, also after a reconnect. Never reserves, sends or renews."""
        checked = self._check(peer, name, args, ttl_ms)
        if isinstance(checked, Result):
            return checked
        scope, method, body = checked
        operation = self._due(scope).get(identifier)
        if operation is None or operation.scope != scope or not method.mutates:
            return Result(Code.INVALID)
        if operation.body != body:
            return Result(Code.INVALID)
        return operation.result or Result(Code.PENDING)

    def cancel(self, peer: Peer, identifier: str) -> None:
        """Withdraw an unclaimed reservation. Afterwards only the device knows the outcome."""
        operation = self._own(peer, identifier)
        if operation and not operation.claimed:
            operation.lose(self._now())

    def unresolved(self, peer: Peer) -> dict[str, str]:
        """IDs whose effect is uncertain, each with the read to reserve as its `readback_for`."""
        scope = self._identify(peer)
        ledger = self._due(scope) if scope else {}
        return {key: str(op.method.readback) for key, op in ledger.items() if op.unresolved}

    def expire(self) -> None:
        for key, ledger in list(self._ledgers.items()):
            self._sweep(ledger)
            if not ledger:
                del self._ledgers[key]

    def restart(self, run: str) -> None:
        """Recovery rule for a server restart, for SV-025 to apply to its durable records."""
        self._begin(run)
        now = self._now()
        for ledger in self._ledgers.values():
            for key, operation in list(ledger.items()):
                operation.lose(now)
                operation.keep_until = now + RETENTION_MS  # Clocks do not compare across boots.
                if not operation.method.mutates:
                    del ledger[key]

    def _identify(self, peer: Peer) -> Scope | None:
        principal = peer.admission.principal
        if isinstance(principal, DemoPrincipal) or principal.board is not self._board:
            return None
        scope = principal.scope
        complete = scope.principal and scope.household and scope.device
        return scope if complete and self._current(peer.admission) else None

    def _permitted(self, peer: Peer, name: str) -> Scope | None:
        """Default deny. A mutation also needs its readback, or it could stay unresolved."""
        principal, method = peer.admission.principal, self._methods.get(name)
        if method is None or isinstance(principal, DemoPrincipal) or not opaque(peer.sid):
            return None
        if "tools" not in principal.features or "tools" not in peer.negotiated:
            return None
        needed = {name, method.readback or name}
        return self._identify(peer) if needed <= peer.advertised & peer.allowed else None

    def _check(
        self, peer: Peer, name: str, args: str, ttl_ms: int
    ) -> tuple[Scope, Method, tuple[str, str, int]] | Result:
        scope = self._permitted(peer, name)
        if scope is None:
            return Result(Code.DENIED)
        method = self._methods[name]
        parsed = parse_args(args)
        if parsed is None or not method.args(parsed):
            return Result(Code.INVALID)
        if type(ttl_ms) is not int or not 1 <= ttl_ms <= MAX_TTL_MS:
            return Result(Code.INVALID)
        return scope, method, (name, canonical(parsed), ttl_ms)

    def _due(self, scope: Scope) -> _Ledger:
        ledger = self._ledgers.get((scope.household, scope.device), {})
        self._sweep(ledger)
        return ledger

    def _own(self, peer: Peer, identifier: str) -> _Operation | None:
        """An operation that this very connection reserved, whether or not it is still current."""
        principal = peer.admission.principal
        if isinstance(principal, DemoPrincipal):
            return None
        operation = self._due(principal.scope).get(identifier)
        return operation if operation and operation.admission is peer.admission else None

    def _sweep(self, ledger: _Ledger) -> None:
        now = self._now()
        for key, operation in list(ledger.items()):
            if operation.result is None and (
                now >= operation.due_ms or not (operation.claimed or operation.live())
            ):
                operation.lose(now)
            if operation.result and now >= operation.keep_until and not operation.unresolved:
                del ledger[key]
