"""Decide who may connect, before anything is allocated for the connection.

Checks follow ADM-1 to ADM-5 of contracts/v1/lifecycle.md and stop at the first failure. Only the
headers named here are read. A claimed device ID, MAC, household or IP has no way in.

Rule: no method awaits, and all run on the event loop thread, so each call is one atomic step.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from mikrobi.identity.credentials import Digest
from mikrobi.identity.directory import Directory
from mikrobi.identity.principals import Board, DemoPrincipal, DevicePrincipal, Redacted
from mikrobi.identity.quotas import BUSY_RETRY_S, Budget, Ledger, Quota, Reservation, Usage

type Headers = Iterable[tuple[str, str]]

SUBPROTOCOL = "mikrobi.v1"
DEVICE_SOCKET = "GET", "/mikrobi/v1/"
DEMO_SOCKET = "GET", "/mikrobi/v1/demo/"
DEMO_SESSION = "POST", "/mikrobi/v1/demo/session"
DEMO_COOKIE = "mikrobi_demo"
# Slots and stored grants cost memory. A grant only bridges the time from challenge to upgrade.
MAX_SLOTS = MAX_GRANTS = 1_024
MAX_GRANT_TTL_MS = 600_000


class Reason(StrEnum):
    """Safe to log. All credential failures look alike on purpose."""

    ROUTE = "route"
    QUERY = "query"
    UPGRADE = "upgrade"
    CREDENTIAL = "credential"
    PROFILE = "profile"
    ORIGIN = "origin"
    CHALLENGE = "challenge"
    GRANT = "grant"
    BINDING = "binding"
    QUOTA = "quota"
    CAPACITY = "capacity"


STATUS = {
    Reason.ROUTE: 404,
    Reason.QUERY: 400,
    Reason.UPGRADE: 426,
    Reason.CREDENTIAL: 401,
    Reason.PROFILE: 403,
    Reason.ORIGIN: 403,
    Reason.CHALLENGE: 403,
    Reason.GRANT: 401,
    Reason.BINDING: 409,
    Reason.QUOTA: 429,
    Reason.CAPACITY: 503,
}


@dataclass(frozen=True, slots=True)
class Denial:
    reason: Reason
    retry_after_s: int | None = None

    @property
    def status(self) -> int:
        return STATUS[self.reason]


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Admission(Redacted):
    """A handle, compared by identity. A copy or a self-made one is never current."""

    principal: DevicePrincipal | DemoPrincipal


@dataclass(frozen=True, slots=True, repr=False)
class DeviceListener(Redacted):
    """`authority` is the exact Host value that the approved origin receives."""

    authority: str
    boards: frozenset[Board]

    def __post_init__(self) -> None:
        if type(self.boards) is not frozenset:
            raise TypeError("boards must be a frozenset")
        _require_text(self.authority)


@dataclass(frozen=True, slots=True, repr=False)
class DemoListener(Redacted):
    authority: str
    origin: str

    def __post_init__(self) -> None:
        _require_text(self.authority, self.origin)


def _require_text(*values: object) -> None:
    """None would equal the absent header of a request."""
    if any(type(value) is not str or not value for value in values):
        raise TypeError("a listener needs its authority and origin")


@dataclass(frozen=True, slots=True)
class Limits:
    """Service capacity. Robots and the demo never compete for slots, quota or grants."""

    device_slots: int
    demo_slots: int
    demo_quota: Quota
    demo_grants: int
    demo_grant_ttl_ms: int

    def __post_init__(self) -> None:
        for value, least, most in (
            (self.device_slots, 0, MAX_SLOTS),
            (self.demo_slots, 0, MAX_SLOTS),
            (self.demo_grants, 0, MAX_GRANTS),
            (self.demo_grant_ttl_ms, 1, MAX_GRANT_TTL_MS),
        ):
            if type(value) is not int or not least <= value <= most:
                raise ValueError("a limit is not an integer or out of bounds")
        if type(self.demo_quota) is not Quota:
            raise TypeError("the demo quota must be a Quota")


@dataclass(frozen=True, slots=True)
class ServiceUsage:
    """Owner accounting."""

    device_slots: Usage
    demo_slots: Usage
    demo: Usage


@dataclass(frozen=True, slots=True, eq=False)
class _Grant:
    """Valid only on the listener that issued it, up to a monotonic time."""

    digest: Digest
    listener: DemoListener
    until_ms: int


@dataclass(slots=True)
class _Lease:
    charge: Reservation
    slot: Reservation
    budgets: tuple[Budget, ...]
    upgraded: bool = False


class AccessControl:
    """Lifecycle of an admission: `admit`, `commit` once the upgrade is due, `release` at its end.

    Inv: a principal has at most one live admission. Slots in use equal the live admissions.
    After any call here or on the directory, the session owner closes with 1008 every socket whose
    admission is no longer current (ADM-5, ADM-6). It releases every admission that it got.
    """

    def __init__(self, directory: Directory, limits: Limits) -> None:
        self._device_slots = Budget(Quota(limits.device_slots))
        self._demo_slots = Budget(Quota(limits.demo_slots))
        self._demo_budget = Budget(limits.demo_quota)
        self._directory = directory
        self._limits = limits
        self._monotonic_ms = directory.clocks.monotonic_ms
        self._ledger = Ledger(self._monotonic_ms)
        self._live: dict[Admission, _Lease] = {}
        self._grants: list[_Grant] = []

    def inspect_usage(self) -> ServiceUsage:
        return ServiceUsage(
            self._device_slots.usage(), self._demo_slots.usage(), self._demo_budget.usage()
        )

    def admit(
        self, listener: DeviceListener | DemoListener, method: str, target: str, headers: Headers
    ) -> Admission | Denial:
        """Post: an admission holds one slot and one reserved unit of each of its quotas.

        A denial holds nothing and leaves live sessions alone. On the listener that issued it, a
        demo grant is spent as soon as it is checked, also if capacity then refuses. An admission replaces the older one of the same
        principal and takes over its slot.
        """
        headers = tuple(headers)
        device = isinstance(listener, DeviceListener)
        route = DEVICE_SOCKET if device else DEMO_SOCKET
        if refused := _refuse_route(listener.authority, route, method, target, headers):
            return refused
        upgrades = "websocket" in [token.lower() for token in _tokens(headers, "upgrade")]
        if not upgrades or SUBPROTOCOL not in _tokens(headers, "sec-websocket-protocol"):
            return Denial(Reason.UPGRADE)
        if isinstance(listener, DeviceListener):
            return self._admit_device(listener, headers)
        return self._admit_demo(listener, headers)

    def open_demo_session(
        self,
        listener: DemoListener,
        method: str,
        target: str,
        headers: Headers,
        *,
        challenge_passed: bool,
        grant: Digest,
    ) -> Denial | None:
        """Store a new single-use grant for this listener. None means 204 with the cookie.

        Pre: the caller drew the grant's secret at random for this call.
        """
        headers = tuple(headers)
        if refused := _refuse_route(listener.authority, DEMO_SESSION, method, target, headers):
            return refused
        if _single(headers, "origin") != listener.origin:
            return Denial(Reason.ORIGIN)
        if challenge_passed is not True:
            return Denial(Reason.CHALLENGE)
        now = self._monotonic_ms()
        self._grants = [stored for stored in self._grants if now < stored.until_ms]
        if len(self._grants) >= self._limits.demo_grants:
            return Denial(Reason.CAPACITY, BUSY_RETRY_S)
        self._grants.append(_Grant(grant, listener, now + self._limits.demo_grant_ttl_ms))
        return None

    def is_current(self, admission: Admission) -> bool:
        """Check before every effect. False after release, replacement, revocation or rebinding."""
        if admission not in self._live:
            return False
        principal = admission.principal
        return isinstance(principal, DemoPrincipal) or self._directory.holds(principal.scope)

    def commit(self, admission: Admission) -> bool:
        """Charge the admission just before the 101. True only for the call that charged it.

        Upgrade only on True. False has no effect and means either that the admission is not
        current any more or that it was committed before. `is_current` tells the two apart.
        """
        if not self.is_current(admission) or self._live[admission].upgraded:
            return False
        lease = self._live[admission]
        lease.upgraded = True
        return self._ledger.commit(lease.charge)

    def release(self, admission: Admission) -> bool:
        """Return the slot, and the charge too if the upgrade never happened. True exactly once."""
        lease = self._live.pop(admission, None)
        if lease is None:
            return False
        self._ledger.release(lease.charge)
        return self._ledger.release(lease.slot)

    def reserve_usage(self, admission: Admission, units: int) -> Reservation | None:
        """Reserve provider work before starting it. None if fenced, not upgraded or over quota."""
        if not self.is_current(admission) or not self._live[admission].upgraded:
            return None
        return self._ledger.reserve(units, *self._live[admission].budgets)

    def settle_usage(self, reservation: Reservation, used: int) -> bool:
        """Charge what was really used, 0 to cancel. Also legal after the session was fenced."""
        return self._ledger.commit(reservation, used)

    def _admit_device(self, listener: DeviceListener, headers: Headers) -> Admission | Denial:
        identity = self._directory.authenticate(_bearer(headers))
        if identity is None:
            return Denial(Reason.CREDENTIAL)
        if identity.board not in listener.boards:
            return Denial(Reason.PROFILE)
        principal = self._directory.resolve(identity)
        budgets = self._directory.session_budgets(principal.scope) if principal else None
        if principal is None or budgets is None:
            return Denial(Reason.BINDING)
        return self._open(principal, budgets, self._device_slots, self._older(principal))

    def _admit_demo(self, listener: DemoListener, headers: Headers) -> Admission | Denial:
        if _single(headers, "origin") != listener.origin:
            return Denial(Reason.ORIGIN)
        if not self._spend_grant(listener, _demo_grant(headers)):
            return Denial(Reason.GRANT)
        return self._open(DemoPrincipal(), (self._demo_budget,), self._demo_slots, None)

    def _spend_grant(self, listener: DemoListener, presented: Digest | None) -> bool:
        """A grant of another listener is unknown here, and stays usable where it was issued."""
        if presented is None:
            return False
        matching = [stored for stored in self._grants if stored.digest.matches(presented)]
        spent = [stored for stored in matching if stored.listener == listener]
        self._grants = [stored for stored in self._grants if stored not in spent]  # Single use.
        now = self._monotonic_ms()
        return any(now < stored.until_ms for stored in spent)

    def _older(self, principal: DevicePrincipal) -> Admission | None:
        for admission in self._live:
            other = admission.principal
            same = isinstance(other, DevicePrincipal) and (
                other.scope.principal == principal.scope.principal
            )
            if same:
                return admission
        return None

    def _open(
        self,
        principal: DevicePrincipal | DemoPrincipal,
        budgets: tuple[Budget, ...],
        slots: Budget,
        older: Admission | None,
    ) -> Admission | Denial:
        charge = self._ledger.reserve(1, *budgets)
        if charge is None:
            return Denial(Reason.QUOTA, self._ledger.wait_s(1, *budgets))
        if older is not None:
            self.release(older)
        slot = self._ledger.reserve(1, slots)
        if slot is None:
            self._ledger.release(charge)
            return Denial(Reason.CAPACITY, BUSY_RETRY_S)
        admission = Admission(principal)
        self._live[admission] = _Lease(charge, slot, budgets)
        return admission


def hello_board_matches(
    principal: DevicePrincipal | DemoPrincipal, hello: Mapping[str, object]
) -> bool:
    """NEG-6: otherwise close with `policy`/1008. No other claim in the hello is read."""
    return hello.get("board") == principal.board


def _refuse_route(
    authority: str, route: tuple[str, str], method: str, target: str, headers: Headers
) -> Denial | None:
    path, query, _ = target.partition("?")
    if _single(headers, "host") != authority or (method, path) != route:
        return Denial(Reason.ROUTE)
    return Denial(Reason.QUERY) if query else None


def _values(headers: Headers, name: str) -> list[str]:
    return [value for key, value in headers if key.lower() == name]


def _single(headers: Headers, name: str) -> str | None:
    """A repeated header is ambiguous and counts as absent."""
    values = _values(headers, name)
    return values[0] if len(values) == 1 else None


def _tokens(headers: Headers, name: str) -> list[str]:
    return [token.strip() for value in _values(headers, name) for token in value.split(",")]


def _bearer(headers: Headers) -> Digest | None:
    scheme, _, token = (_single(headers, "authorization") or "").partition(" ")
    return Digest.of(token) if scheme == "Bearer" and token else None


def _demo_grant(headers: Headers) -> Digest | None:
    cookies = [cookie for value in _values(headers, "cookie") for cookie in value.split(";")]
    pairs = [cookie.strip().partition("=") for cookie in cookies]
    grants = [value for name, _, value in pairs if name == DEMO_COOKIE]
    return Digest.of(grants[0]) if len(grants) == 1 and grants[0] else None
