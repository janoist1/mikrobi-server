"""Native credential migration for the SV-005 admission owner."""

from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.identity.admission import Denial, Headers, Reason, _bearer
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Clocks, Device, Directory, Household, _Enrollment
from mikrobi.identity.principals import Board, Redacted, Scope
from mikrobi.identity_migration.storage import (
    Snapshot,
    StorageError,
    Store,
    decode,
    encode,
    valid_identifier,
)


def _open_state(store: Store, create: bool) -> Snapshot:
    """Creation owns exactly the version it wrote, even if another writer intervenes."""
    try:
        if create is True:
            initial = encode({})
            store.replace(None, initial)
            return initial
        state = store.load()
    except OSError:
        raise StorageError("identity storage unavailable") from None
    if state is None:
        raise StorageError("identity state missing")
    return state


@dataclass(frozen=True, slots=True, repr=False)
class Companion(Redacted):
    """Server-held binding for one operation. Recheck on each request."""

    scope: Scope
    generation: int


class NativeDirectory(Directory):
    """Pre: serialized calls, trusted clocks and a fixed owner allowlist. Create only
    for a virgin root. The owner approves a fresh, independent native credential
    for the exact authorized device, never from a discovery or client claim.

    Post: enrollment, rotation, revocation and observed expiry commit before
    becoming usable. Re-enroll by rotating above the saved generation floor.
    On uncertain commit fence every scope until the owner reopens the store.

    Inv: one enabled binding per enrollment. No digest is ever reassigned, even
    after restart. Voice uses AccessControl. Each companion operation authenticates
    again and checks the listener and any server-held scope and generation.
    """

    def __init__(
        self,
        clocks: Clocks,
        store: Store,
        households: tuple[Household, ...],
        devices: tuple[Device, ...],
        approves: Callable[[Device, Credential], bool],
        *,
        create: bool = False,
    ) -> None:
        super().__init__(clocks)
        self._store = store
        self._approves = approves
        self._ready = False
        for home in households:
            if home.id in self._households or not valid_identifier(home.id):
                raise ValueError("invalid household inventory")
            super().put_household(home)
        for device in devices:
            if (
                device.id in self._devices
                or not all(
                    valid_identifier(key) for key in (device.id, device.principal, device.household)
                )
                or type(device.board) is not Board
            ):
                raise ValueError("invalid device inventory")
            super().put_device(device)
        self._state = _open_state(store, create)
        self._enrollments = decode(self._state)
        for record in self._enrollments.values():
            if self._binding(record) != record.bound:
                raise StorageError("identity binding changed")
        self._ready = True

    def put_device(self, device: Device) -> None:
        raise ValueError("fixed device inventory")

    def put_household(self, household: Household) -> None:
        raise ValueError("fixed household inventory")

    def holds(self, scope: Scope) -> bool:
        return self._ready and super().holds(scope)

    def enroll(self, principal: str, board: Board, credential: Credential) -> None:
        self._require_ready()
        approved = self._approved(principal, board, credential)
        candidate = self._stage()
        candidate.enroll(principal, board, approved)
        self._commit(candidate)

    def rotate(self, principal: str, credential: Credential, overlap_until_ms: int) -> None:
        self._require_ready()
        board = self._enrollment(principal).board
        approved = self._approved(principal, board, credential)
        candidate = self._stage()
        candidate.rotate(principal, approved, overlap_until_ms)
        self._commit(candidate)

    def revoke(self, principal: str, through: int | None = None) -> None:
        candidate = self._stage()
        candidate.revoke(principal, through)
        self._commit(candidate)

    def companion(
        self, board: Board, headers: Headers, *, required: Companion | None = None
    ) -> Companion | Denial:
        """After exact service routing, before effects. Pass the server grant for scoped work."""
        presented = _bearer(headers)
        identity = self.authenticate(presented)
        if identity is None or presented is None:
            return Denial(Reason.CREDENTIAL)
        if identity.board is not board:
            return Denial(Reason.PROFILE)
        principal = self.resolve(identity)
        if principal is None:
            return Denial(Reason.BINDING)
        # SV-005 returns a binding without a generation. Preserve its full active scan.
        (generation,) = (
            c.generation
            for r in self._enrollments.values()
            for c in r.active
            if c.digest.matches(presented)
        )
        result = Companion(principal.scope, generation)
        if required is not None and required != result:
            return Denial(Reason.PROFILE)
        return result

    def _require_ready(self) -> None:
        if not self._ready:
            raise StorageError("reopen identity storage")

    def _approved(self, principal: str, board: Board, credential: Credential) -> Credential:
        identifiers = (
            "",
            *self._devices,
            *self._households,
            *(d.principal for d in self._devices.values()),
        )
        if any(credential.digest.matches(Digest.of(key)) for key in identifiers):
            raise ValueError("native enrollment denied")
        devices = [d for d in self._devices.values() if d.enabled and d.principal == principal]
        if len(devices) != 1 or devices[0].board is not board:
            raise ValueError("device unavailable")
        device = devices[0]
        home = self._households.get(device.household)
        # Snapshot before the owner callback. Do not retain a caller-owned digest.
        approved = Credential(
            Digest(credential.digest._value),
            credential.generation,
            credential.from_ms,
            credential.until_ms,
        )

        if (
            home is None
            or not home.enabled
            or self._approves(device, credential) is not True
            or not approved.digest.matches(credential.digest)
        ):
            raise ValueError("native enrollment denied")
        return approved

    def _stage(self) -> Directory:
        """Run SV-005 transitions on a detached copy. Keep live session budgets in place."""
        self._require_ready()
        candidate = Directory(self.clocks)
        candidate._devices = self._devices
        candidate._households = self._households
        candidate._enrollments = {
            key: _Enrollment(
                r.principal, r.board, r.active.copy(), r.retired.copy(), r.newest, r.epoch, r.bound
            )
            for key, r in self._enrollments.items()
        }
        return candidate

    def _commit(self, candidate: Directory) -> None:
        self._ready = False
        try:
            state = encode(candidate._enrollments)
            self._store.replace(self._state, state)
        except OSError:
            raise StorageError("identity commit failed") from None
        self._state = state
        self._enrollments = candidate._enrollments
        self._ready = True

    def _retire_ended(self) -> int:
        """SV-005 calls this even on missing or bad authentication. Persist only on change."""
        self._require_ready()
        now = self.clocks.utc_ms()
        if any(c.until_ms <= now for r in self._enrollments.values() for c in r.active):
            candidate = self._stage()
            for record in candidate._enrollments.values():
                self._retire(record, lambda c: c.until_ms <= now)
            self._commit(candidate)
        return now
