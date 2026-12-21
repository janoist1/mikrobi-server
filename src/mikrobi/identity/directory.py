"""The owner's records: households, devices and the credentials of each principal.

The records are the only source of identity. Mutations are synchronous, belong to the event loop
thread and take effect for the next call. Error messages never contain identifiers or secrets.
"""

from dataclasses import dataclass

from mikrobi.identity.credentials import Credential, Digest, require_integers
from mikrobi.identity.principals import Board, DevicePrincipal, RobotPrincipal, Scope, SimPrincipal
from mikrobi.identity.quotas import Budget, Quota

PRINCIPALS: dict[Board, type[RobotPrincipal] | type[SimPrincipal]] = {
    Board.T25S: RobotPrincipal,
    Board.SIM: SimPrincipal,
}


@dataclass(frozen=True, slots=True)
class Household:
    id: str
    features: frozenset[str]
    quota: Quota
    enabled: bool = True

    def __post_init__(self) -> None:
        if type(self.features) is not frozenset:
            raise TypeError("features must be a frozenset")


@dataclass(frozen=True, slots=True)
class Device:
    """An allowlisted device and the one principal that may act for it."""

    id: str
    household: str
    principal: str
    board: Board
    quota: Quota
    enabled: bool = True


@dataclass(slots=True)
class Enrollment:
    """Inv: generations increase, a digest is never enrolled twice, `revoked_through` and `epoch`
    never decrease. Dead credentials stay listed, so that a leaked secret cannot come back."""

    principal: str
    board: Board
    credentials: list[Credential]
    revoked_through: int = 0
    epoch: int = 0
    bound: tuple[str, str] | None = None

    def scope(self) -> Scope | None:
        return Scope(self.principal, *self.bound, self.epoch) if self.bound else None


class Directory:
    def __init__(self) -> None:
        self._households: dict[str, Household] = {}
        self._devices: dict[str, Device] = {}
        self._enrollments: dict[str, Enrollment] = {}
        self._budgets: dict[tuple[str, str], Budget] = {}

    # Owner operations

    def put_household(self, household: Household) -> None:
        """Add or replace. Live sessions keep the features that they were admitted with."""
        self._households[household.id] = household
        self._put_budget("household", household.id, household.quota)
        self._rebind()

    def put_device(self, device: Device) -> None:
        """Add or replace. Usage stays with the device ID."""
        self._devices[device.id] = device
        self._put_budget("device", device.id, device.quota)
        self._rebind()

    def enroll(self, principal: str, board: Board, credential: Credential) -> None:
        """Pre: a new principal and a digest that no principal ever had."""
        if principal in self._enrollments:
            raise ValueError("the principal is already enrolled")
        self._require_new(credential, 0)
        self._enrollments[principal] = Enrollment(principal, Board(board), [credential])
        self._rebind()

    def rotate(self, principal: str, credential: Credential, overlap_until_ms: int) -> None:
        """Pre: a higher generation than any before, and a new digest.

        Post: older generations end at `overlap_until_ms` at the latest. Rotation is no
        revocation: live sessions and the epoch stay.
        """
        require_integers(overlap_until_ms)
        enrollment = self._enrollment(principal)
        self._require_new(credential, self._newest(enrollment))
        enrollment.credentials = [
            Credential(c.digest, c.generation, c.from_ms, min(c.until_ms, overlap_until_ms))
            for c in enrollment.credentials
        ] + [credential]

    def revoke(self, principal: str, through: int | None = None) -> None:
        """Revoke all generations up to `through`, by default all that exist.

        Post: none of them is ever admitted again, and every scope issued so far is void, also one
        that a newer generation obtained (ADM-6).
        """
        enrollment = self._enrollment(principal)
        boundary = self._newest(enrollment) if through is None else through
        require_integers(boundary)
        enrollment.revoked_through = max(enrollment.revoked_through, boundary)
        enrollment.epoch += 1

    # Queries

    def authenticate(self, presented: Digest | None, now_ms: int) -> Enrollment | None:
        """Every credential is compared, so timing does not tell which one came close."""
        if presented is None:
            return None
        found = None
        for enrollment in self._enrollments.values():
            for credential in enrollment.credentials:
                if credential.digest.matches(presented):
                    found = enrollment, credential
        if found is None:
            return None
        enrollment, credential = found
        revoked = credential.generation <= enrollment.revoked_through
        valid = credential.from_ms <= now_ms < credential.until_ms
        return enrollment if valid and not revoked else None

    def resolve(self, enrollment: Enrollment) -> DevicePrincipal | None:
        """The principal with a frozen view of its own household, or None without a binding."""
        scope = enrollment.scope()
        if scope is None:
            return None
        return PRINCIPALS[enrollment.board](scope, self._households[scope.household].features)

    def holds(self, scope: Scope) -> bool:
        """Whether the scope is still what its principal resolves to, in the same epoch."""
        enrollment = self._enrollments.get(scope.principal)
        return enrollment is not None and enrollment.scope() == scope

    def budgets(self, scope: Scope) -> tuple[Budget, Budget]:
        """The device's and the household's own budget."""
        return self._budgets["device", scope.device], self._budgets["household", scope.household]

    # Internals

    def _put_budget(self, kind: str, owner: str, quota: Quota) -> None:
        self._budgets.setdefault((kind, owner), Budget(quota)).quota = quota

    def _enrollment(self, principal: str) -> Enrollment:
        if principal not in self._enrollments:
            raise ValueError("unknown principal")
        return self._enrollments[principal]

    @staticmethod
    def _newest(enrollment: Enrollment) -> int:
        return max(enrollment.revoked_through, enrollment.credentials[-1].generation)

    def _require_new(self, credential: Credential, newest: int) -> None:
        if credential.generation <= newest:
            raise ValueError("the credential generation must increase")
        known = (c for e in self._enrollments.values() for c in e.credentials)
        if any(c.digest.matches(credential.digest) for c in known):
            raise ValueError("the credential was enrolled before")

    def _binding(self, enrollment: Enrollment) -> tuple[str, str] | None:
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
