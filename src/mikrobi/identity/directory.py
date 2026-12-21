"""The owner's records: households, devices and the credentials of each principal.

The records are the only source of identity. Mutations are synchronous, belong to the event loop
thread and take effect for the next call. Error messages never contain identifiers or secrets.
Only `session_budgets` returns live state, all other results are immutable copies.
"""

from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.identity.credentials import Credential, Digest, require_integers
from mikrobi.identity.principals import (
    Board,
    DevicePrincipal,
    Redacted,
    RobotPrincipal,
    Scope,
    SimPrincipal,
)
from mikrobi.identity.quotas import Budget, Quota, Usage

PRINCIPALS: dict[Board, type[RobotPrincipal] | type[SimPrincipal]] = {
    Board.T25S: RobotPrincipal,
    Board.SIM: SimPrincipal,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Clocks:
    """UTC decides credential validity and nothing else. Every duration is monotonic."""

    utc_ms: Callable[[], int]
    monotonic_ms: Callable[[], int]


@dataclass(frozen=True, slots=True, repr=False)
class Household(Redacted):
    id: str
    features: frozenset[str]
    quota: Quota
    enabled: bool = True

    def __post_init__(self) -> None:
        if type(self.features) is not frozenset:
            raise TypeError("features must be a frozenset")
        _require_policy(self.quota, self.enabled)


@dataclass(frozen=True, slots=True, repr=False)
class Device(Redacted):
    """An allowlisted device and the one principal that may act for it."""

    id: str
    household: str
    principal: str
    board: Board
    quota: Quota
    enabled: bool = True

    def __post_init__(self) -> None:
        _require_policy(self.quota, self.enabled)


def _require_policy(quota: object, enabled: object) -> None:
    """A string such as "false" is truthy and would enable the record."""
    if type(quota) is not Quota or type(enabled) is not bool:
        raise TypeError("a record needs a Quota and a boolean")


@dataclass(frozen=True, slots=True, repr=False)
class Authenticated(Redacted):
    """What a credential proved at one moment. It does not follow later changes.

    `scope` is None if the principal had no usable binding.
    """

    board: Board
    scope: Scope | None


@dataclass(slots=True, repr=False)
class _Enrollment(Redacted):
    """Inv: `newest` is the highest generation ever enrolled or revoked. It and `epoch` never
    decrease. A credential leaves `active` for good when it expires or is revoked.

    `retired` holds the digests of all dead credentials, so that a leaked secret cannot come back.
    It grows by one digest per rotation and is read only when a credential is added. Rotation is a
    rare owner action: a daily one for ten years leaves fewer than 4,000 digests per principal.
    `active` holds the current credential and those whose overlap has not ended.
    """

    principal: str
    board: Board
    active: list[Credential]
    retired: list[Digest]
    newest: int
    epoch: int = 0
    bound: tuple[str, str] | None = None

    def scope(self) -> Scope | None:
        return Scope(self.principal, *self.bound, self.epoch) if self.bound else None


class Directory:
    """UTC may be adjusted at any time. Every authentication, enrollment and rotation retires all
    credentials that have ended by then, so a later step back revives none of them. A step forward
    can end an overlap early. That fails closed, and a credential that has not ended keeps working.
    After a step back a credential waits until UTC reaches its start again.
    """

    def __init__(self, clocks: Clocks) -> None:
        self.clocks = clocks
        self._households: dict[str, Household] = {}
        self._devices: dict[str, Device] = {}
        self._enrollments: dict[str, _Enrollment] = {}
        self._budgets: dict[tuple[str, str], Budget] = {}

    # Owner operations

    def put_household(self, household: Household) -> None:
        """Add or replace. Live sessions keep the features that they were admitted with."""
        self._households[household.id] = household
        self._put_budget("household", household.id, household.quota)
        self._rebind()

    def put_device(self, device: Device) -> None:
        """Add or replace. Usage stays with the device ID, see `Budget.change`."""
        self._devices[device.id] = device
        self._put_budget("device", device.id, device.quota)
        self._rebind()

    def enroll(self, principal: str, board: Board, credential: Credential) -> None:
        """Pre: a new principal and a digest that no principal ever had."""
        if principal in self._enrollments:
            raise ValueError("the principal is already enrolled")
        if type(board) is not Board:
            raise ValueError("unknown board")
        self._require_new(credential, 0)
        self._enrollments[principal] = _Enrollment(
            principal, board, [credential], [], credential.generation
        )
        self._retire_ended()
        self._rebind()

    def rotate(self, principal: str, credential: Credential, overlap_until_ms: int) -> None:
        """Pre: a higher generation than any before, and a new digest.

        Post: older generations end at `overlap_until_ms` at the latest. Rotation is no
        revocation: live sessions and the epoch stay.
        """
        require_integers(overlap_until_ms)
        enrollment = self._enrollment(principal)
        self._require_new(credential, enrollment.newest)
        enrollment.active = [
            Credential(c.digest, c.generation, c.from_ms, min(c.until_ms, overlap_until_ms))
            for c in enrollment.active
        ] + [credential]
        enrollment.newest = credential.generation
        self._retire_ended()

    def revoke(self, principal: str, through: int | None = None) -> None:
        """Revoke all generations up to `through`, by default all that exist.

        Post: none of them is ever admitted again, and every scope issued so far is void, also one
        that a newer generation obtained (ADM-6).
        """
        enrollment = self._enrollment(principal)
        boundary = enrollment.newest if through is None else through
        require_integers(boundary)
        self._retire(enrollment, lambda c: c.generation <= boundary)
        enrollment.newest = max(enrollment.newest, boundary)
        enrollment.epoch += 1

    def inspect_device_usage(self, device: str) -> Usage:
        """Owner accounting. Sessions book through `session_budgets`."""
        return self._inspect("device", device)

    def inspect_household_usage(self, household: str) -> Usage:
        """Owner accounting. Sessions book through `session_budgets`."""
        return self._inspect("household", household)

    # Queries

    def authenticate(self, presented: Digest | None) -> Authenticated | None:
        """Every active credential is compared, so timing does not tell which one came close."""
        now = self._retire_ended()
        if presented is None:
            return None
        found = None
        for enrollment in self._enrollments.values():
            for credential in enrollment.active:
                if credential.digest.matches(presented):
                    found = enrollment, credential
        if found is None or now < found[1].from_ms:
            return None
        return Authenticated(found[0].board, found[0].scope())

    def resolve(self, identity: Authenticated) -> DevicePrincipal | None:
        """The principal with a frozen view of its own household.

        None if there was no binding, or if a revocation or rebinding happened since.
        """
        scope = identity.scope
        if scope is None or not self.holds(scope):
            return None
        board = self._enrollments[scope.principal].board
        return PRINCIPALS[board](scope, self._households[scope.household].features)

    def holds(self, scope: Scope) -> bool:
        """Whether the scope is still what its principal resolves to, in the same epoch."""
        enrollment = self._enrollments.get(scope.principal)
        return enrollment is not None and enrollment.scope() == scope

    def session_budgets(self, scope: Scope) -> tuple[Budget, Budget] | None:
        """The device's and the household's budget, only for a scope that still holds.

        For `AccessControl`, which books on them and does not hand them out.
        """
        if not self.holds(scope):
            return None
        return self._budgets["device", scope.device], self._budgets["household", scope.household]

    # Internals

    def _put_budget(self, kind: str, owner: str, quota: Quota) -> None:
        budget = self._budgets.setdefault((kind, owner), Budget(quota))
        budget.change(quota, self.clocks.monotonic_ms())

    def _inspect(self, kind: str, owner: str) -> Usage:
        if (kind, owner) not in self._budgets:
            raise ValueError(f"unknown {kind}")
        return self._budgets[kind, owner].usage()

    def _enrollment(self, principal: str) -> _Enrollment:
        if principal not in self._enrollments:
            raise ValueError("unknown principal")
        return self._enrollments[principal]

    @staticmethod
    def _retire(enrollment: _Enrollment, dead: Callable[[Credential], bool]) -> None:
        enrollment.retired += [c.digest for c in enrollment.active if dead(c)]
        enrollment.active = [c for c in enrollment.active if not dead(c)]

    def _retire_ended(self) -> int:
        """Post: no active credential has ended by the returned UTC time."""
        now = self.clocks.utc_ms()
        for enrollment in self._enrollments.values():
            self._retire(enrollment, lambda c: now >= c.until_ms)
        return now

    def _require_new(self, credential: Credential, newest: int) -> None:
        if credential.generation <= newest:
            raise ValueError("the credential generation must increase")
        for enrollment in self._enrollments.values():
            known = [c.digest for c in enrollment.active] + enrollment.retired
            if any(digest.matches(credential.digest) for digest in known):
                raise ValueError("the credential was enrolled before")

    def _binding(self, enrollment: _Enrollment) -> tuple[str, str] | None:
        """Exactly one enabled device, of the principal's board, in an enabled household."""
        devices = [
            device
            for device in self._devices.values()
            if device.principal == enrollment.principal and device.enabled
        ]
        if len(devices) != 1 or devices[0].board != enrollment.board:
            return None
        household = self._households.get(devices[0].household)
        return (devices[0].id, household.id) if household and household.enabled else None

    def _rebind(self) -> None:
        for enrollment in self._enrollments.values():
            bound = self._binding(enrollment)
            if bound != enrollment.bound:
                enrollment.bound = bound
                enrollment.epoch += 1
