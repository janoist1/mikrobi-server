"""Synthetic owner and clients. Both transports use the actual SV-005 directory."""

import fcntl
import json
import os
import pickle
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from mikrobi.identity.admission import (
    DEMO_SESSION,
    DEMO_SOCKET,
    DEVICE_SOCKET,
    AccessControl,
    Admission,
    DemoListener,
    Denial,
    DeviceListener,
    Limits,
    Reason,
)
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Clocks, Device, Household
from mikrobi.identity.principals import Board, DemoPrincipal, Scope
from mikrobi.identity.quotas import Quota
from mikrobi.identity_migration.directory import Companion, NativeDirectory
from mikrobi.identity_migration.file import FileStore
from mikrobi.identity_migration.storage import (
    MemoryStore,
    Snapshot,
    StorageError,
    Store,
    decode,
    encode,
)

QUOTA = Quota(10)
HOMES = (Household("h1", frozenset(), QUOTA), Household("h2", frozenset(), QUOTA))
ONE = Device("d1", "h1", "p1", Board.T25S, QUOTA)
TWO = Device("d2", "h2", "p2", Board.SIM, QUOTA)
ROBOT = DeviceListener("robot.invalid", frozenset({Board.T25S}))
SIM = DeviceListener("sim.invalid", frozenset({Board.SIM}))
DEMO = DemoListener("demo.invalid", "https://demo.invalid")
UPGRADE = [("Upgrade", "websocket"), ("Sec-WebSocket-Protocol", "mikrobi.v1")]
LIMITS = Limits(2, 1, QUOTA, 1, 100)


def credential(label: str, generation: int = 1, start: int = 0, end: int = 100) -> Credential:
    return Credential(Digest.of(label), generation, start, end)


def headers(label: str) -> list[tuple[str, str]]:
    return [
        ("Authorization", f"Bearer {label}"),
        ("Device-Id", TWO.id),
        ("Household", TWO.household),
    ]


def voice(
    access: AccessControl, label: str, listener: DeviceListener = ROBOT
) -> Admission | Denial:
    return access.admit(
        listener, *DEVICE_SOCKET, [("Host", listener.authority), *UPGRADE, *headers(label)]
    )


class Owner:
    now = 10

    def __init__(self, store: Store) -> None:
        self.store = store
        self.rescue = Digest.of("synthetic-rescue")

    def approves(self, device: Device, candidate: Credential) -> bool:
        # Owner-controlled native inventory. No discovery, grant or rescue enrollment.
        return any(
            candidate.digest.matches(Digest.of(label))
            for label in (("alpha", "beta", "gamma") if device == ONE else ("delta", "alpha"))
        )

    def open(
        self, *, create: bool = False, devices: tuple[Device, ...] = (ONE, TWO)
    ) -> NativeDirectory:
        return NativeDirectory(
            Clocks(utc_ms=lambda: self.now, monotonic_ms=lambda: 0),
            self.store,
            HOMES,
            devices,
            self.approves,
            create=create,
        )

    def migrated(self) -> NativeDirectory:
        native = self.open(create=True)
        native.enroll(ONE.principal, ONE.board, credential("alpha"))
        native.enroll(TWO.principal, TWO.board, credential("delta"))
        return native


@pytest.fixture(params=["memory", "file"])
def owner(request: pytest.FixtureRequest, tmp_path: Path) -> Owner:
    return Owner(MemoryStore() if request.param == "memory" else FileStore(str(tmp_path)))


def test_native_only_and_legacy_rescue(owner: Owner) -> None:
    native = owner.open(create=True)
    for label in ("synthetic-rescue", "demo-grant", ONE.id, "delta"):
        with pytest.raises(ValueError):
            native.enroll(ONE.principal, ONE.board, credential(label))
    native.enroll(ONE.principal, ONE.board, credential("alpha"))
    access = AccessControl(native, LIMITS)
    demo = [("Host", DEMO.authority), ("Origin", DEMO.origin)]
    assert (
        access.open_demo_session(
            DEMO, *DEMO_SESSION, demo, challenge_passed=True, grant=Digest.of("demo-grant")
        )
        is None
    )
    for wrong in ("synthetic-rescue", "demo-grant", ONE.id, "unknown"):
        assert voice(access, wrong) == Denial(Reason.CREDENTIAL)
        assert native.companion(ONE.board, headers(wrong)) == Denial(Reason.CREDENTIAL)
    cookie = [("Cookie", "mikrobi_demo=demo-grant")]
    assert native.companion(ONE.board, cookie) == Denial(Reason.CREDENTIAL)
    assert native.companion(ONE.board, headers("alpha") * 2) == Denial(Reason.CREDENTIAL)
    admitted = access.admit(DEMO, *DEMO_SOCKET, [*demo, *UPGRADE, *cookie])
    assert isinstance(admitted, Admission) and isinstance(admitted.principal, DemoPrincipal)
    native.rotate(ONE.principal, credential("beta", 2), 20)
    native.revoke(ONE.principal)
    assert owner.rescue.matches(Digest.of("synthetic-rescue"))
    assert owner.open().authenticate(owner.rescue) is None


def test_routes_replacement_and_scope(owner: Owner) -> None:
    native = owner.migrated()
    access = AccessControl(native, LIMITS)
    first = voice(access, "alpha")
    other = voice(access, "delta", SIM)
    assert isinstance(first, Admission) and access.commit(first)
    assert isinstance(other, Admission) and access.commit(other)
    a = native.companion(ONE.board, headers("alpha"))
    b = native.companion(TWO.board, headers("delta"))
    assert isinstance(a, Companion) and isinstance(b, Companion)
    assert a.scope == Scope("p1", "d1", "h1", 1)
    assert b.scope == Scope("p2", "d2", "h2", 1)
    assert not isinstance(first.principal, DemoPrincipal) and first.principal.scope == a.scope
    assert native.companion(ONE.board, headers("alpha"), required=b) == Denial(Reason.PROFILE)
    assert native.companion(ONE.board, headers("delta")) == Denial(Reason.PROFILE)
    assert voice(access, "alpha", SIM) == Denial(Reason.PROFILE)
    assert voice(access, "delta") == Denial(Reason.PROFILE)
    assert access.admit(
        ROBOT, *DEMO_SOCKET, [("Host", ROBOT.authority), *UPGRADE, *headers("alpha")]
    ) == Denial(Reason.ROUTE)
    assert access.is_current(first)
    second = voice(access, "alpha")
    assert isinstance(second, Admission) and access.commit(second)
    assert not access.is_current(first) and access.is_current(other)
    native.revoke(ONE.principal)
    assert not access.is_current(second) and access.is_current(other)
    assert native.companion(ONE.board, headers("alpha"), required=a) == Denial(Reason.CREDENTIAL)


def test_overlap_and_observed_expiry(owner: Owner) -> None:
    native = owner.migrated()
    native.rotate("p1", credential("beta", 2, 15, 50), 20)
    assert native.authenticate(Digest.of("beta")) is None
    owner.now = 15
    native = owner.open()
    old = native.companion(ONE.board, headers("alpha"))
    new = native.companion(ONE.board, headers("beta"))
    assert isinstance(old, Companion) and old.generation == 1
    assert isinstance(new, Companion) and new == Companion(old.scope, 2)
    assert native.companion(ONE.board, headers("beta"), required=old) == Denial(Reason.PROFILE)
    assert native.companion(ONE.board, headers("beta"), required=new) == new
    owner.now = 20
    assert voice(AccessControl(native, LIMITS), "alpha") == Denial(Reason.CREDENTIAL)
    assert native.companion(ONE.board, headers("beta")) == new
    owner.now = 50
    assert native.authenticate(None) is None
    owner.now = 16
    restored = owner.open()
    for label in ("alpha", "beta"):
        assert restored.companion(ONE.board, headers(label)) == Denial(Reason.CREDENTIAL)
        with pytest.raises(ValueError):
            restored.rotate("p1", credential(label, 3), 80)
    assert restored.authenticate(Digest.of("delta")) is not None


def test_revoke_restart_reenroll(owner: Owner) -> None:
    native = owner.migrated()
    native.rotate("p1", credential("beta", 2), 90)
    current = native.companion(ONE.board, headers("beta"))
    assert isinstance(current, Companion)
    native.revoke("p1", through=1)
    native = owner.open()
    assert native.authenticate(Digest.of("alpha")) is None
    assert native.authenticate(Digest.of("beta")) is not None
    assert native.companion(ONE.board, headers("beta"), required=current) == Denial(Reason.PROFILE)
    native.revoke("p1", through=6)
    native = owner.open()
    with pytest.raises(ValueError):
        native.rotate("p2", credential("alpha", 7), 12)
    with pytest.raises(ValueError):
        native.rotate("p1", credential("gamma", 6), 12)
    native.rotate("p1", credential("gamma", 7), 12)
    reloaded = owner.open()
    assert reloaded.authenticate(Digest.of("beta")) is None
    assert reloaded.authenticate(Digest.of("gamma")) is not None
    assert not reloaded.holds(current.scope)


def test_allowlist_is_authoritative(owner: Owner) -> None:
    native = owner.open(create=True)
    for principal, board in (("missing", ONE.board), ("p1", TWO.board)):
        with pytest.raises(ValueError):
            native.enroll(principal, board, credential("alpha"))
    native.enroll("p1", ONE.board, credential("alpha"))
    with pytest.raises(ValueError):
        native.put_device(replace(ONE, household="h2"))
    with pytest.raises(ValueError):
        native.put_household(replace(HOMES[0], enabled=False))
    for devices in (
        (replace(ONE, household="h2"),),
        (replace(ONE, enabled=False),),
        (ONE, ONE),
        (TWO,),
    ):
        with pytest.raises((ValueError, StorageError)):
            owner.open(devices=devices)


def test_private_state(owner: Owner) -> None:
    native = owner.migrated()
    native.revoke("p1")
    state = owner.store.load()
    assert isinstance(state, Snapshot)
    assert str(state) == "Snapshot(redacted)"
    with pytest.raises(TypeError):
        pickle.dumps(state)
    assert all(label not in state._data for label in (b"alpha", b"delta", b"synthetic-rescue"))
    assert owner.rescue._value.hex().encode() not in state._data


def test_stale_writer_and_missing_store(owner: Owner) -> None:
    with pytest.raises(StorageError):
        owner.open()
    native = owner.migrated()
    with pytest.raises(StorageError):
        owner.open(create=True)
    stale = owner.open()
    native.revoke("p1")
    with pytest.raises(StorageError):
        stale.revoke("p2")
    with pytest.raises(StorageError):
        stale.authenticate(Digest.of("alpha"))
    assert owner.open().authenticate(Digest.of("alpha")) is None
    assert owner.open().authenticate(Digest.of("delta")) is not None


@pytest.mark.parametrize("after", [False, True])
def test_interrupted_enrollment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    store = FileStore(str(tmp_path))
    owner = Owner(store)
    native = owner.migrated()
    access = AccessControl(native, LIMITS)
    first = voice(access, "alpha")
    assert isinstance(first, Admission) and access.commit(first)
    commit = store.replace

    def interrupt(expected: Snapshot | None, new: Snapshot) -> None:
        if after:
            commit(expected, new)
        raise InterruptedError("synthetic interrupt")

    with monkeypatch.context() as patch:
        patch.setattr(store, "replace", interrupt)
        with pytest.raises(StorageError):
            native.rotate("p1", credential("beta", 2), 10)
    assert not access.is_current(first)
    restored = Owner(FileStore(str(tmp_path))).open()
    assert (restored.authenticate(Digest.of("alpha")) is None) is after
    assert (restored.authenticate(Digest.of("beta")) is not None) is after
    assert restored.authenticate(Digest.of("delta")) is not None
    if after:
        with pytest.raises(ValueError):
            restored.rotate("p2", credential("alpha", 3), 10)
    else:
        restored.rotate("p1", credential("beta", 2), 10)


def test_failed_expiry_fences_owner(owner: Owner, monkeypatch: pytest.MonkeyPatch) -> None:
    native = owner.migrated()

    def full(expected: Snapshot | None, new: Snapshot) -> None:
        raise OSError("synthetic private detail")

    monkeypatch.setattr(owner.store, "replace", full)
    owner.now = 100
    with pytest.raises(StorageError) as error:
        native.authenticate(None)
    assert "private" not in str(error.value)
    owner.now = 10
    with pytest.raises(StorageError):
        native.authenticate(Digest.of("alpha"))


@pytest.mark.parametrize("step", ["data", "rename", "directory"])
def test_atomic_file_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    import mikrobi.identity_migration.file as adapter

    owner = Owner(FileStore(str(tmp_path)))
    native = owner.migrated()
    calls: list[str] = []

    def fail(point: str) -> None:
        calls.append(point)
        if step == point:
            raise OSError("synthetic fault")

    def sync_file(fd: int) -> None:
        fail("directory" if calls else "data")
        os.fsync(fd)

    def move(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
        fail("rename")
        os.replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(adapter, "fsync", sync_file)
        patch.setattr(adapter, "replace", move)
        with pytest.raises(StorageError):
            native.revoke("p1")
    assert calls == ["data", "rename", "directory"][: len(calls)]
    assert len(list(tmp_path.iterdir())) == 1
    assert (owner.open().authenticate(Digest.of("alpha")) is None) is (step == "directory")


def test_file_permissions_and_corruption(tmp_path: Path) -> None:
    owner = Owner(FileStore(str(tmp_path)))
    owner.migrated()
    (path,) = tmp_path.iterdir()
    assert path.stat().st_mode & 0o777 == 0o600
    for target, mode in ((path, 0o644), (tmp_path, 0o755)):
        before = target.stat().st_mode
        target.chmod(mode)
        with pytest.raises(StorageError):
            owner.open()
        target.chmod(before)
    data = path.read_bytes()
    for broken in (b"", data[:-1], data.replace(b"p1", b"p3"), b"synthetic-private"):
        path.write_bytes(broken)
        with pytest.raises(StorageError) as error:
            owner.open()
        assert "synthetic-private" not in str(error.value)
    path.write_bytes(data)
    other = tmp_path / "other"
    path.rename(other)
    path.symlink_to(other)
    with pytest.raises(StorageError):
        owner.open()
    path.unlink()
    path.hardlink_to(other)
    with pytest.raises(StorageError):
        owner.open()


def test_snapshot_invariants(tmp_path: Path) -> None:
    owner = Owner(FileStore(str(tmp_path)))
    owner.migrated()
    (path,) = tmp_path.iterdir()
    version, rows = json.loads(path.read_bytes()[32:])
    first = rows[0]
    for content in (
        [version + 1, rows],
        [version, [first, first]],
        [version, [[*first[:4], 0, *first[5:]]]],
        [version, [[*first[:5], [[first[5][0][0], 2, 0, 100]], []]]],
        [version, [[*first[:6], [first[5][0][0]]]]],
    ):
        body = json.dumps(content, separators=(",", ":")).encode()
        path.write_bytes(sha256(body).digest() + body)
        with pytest.raises(StorageError):
            owner.open()


def test_full_store_keeps_previous_state(owner: Owner, monkeypatch: pytest.MonkeyPatch) -> None:
    native = owner.migrated()
    with monkeypatch.context() as patch:
        patch.setattr("mikrobi.identity_migration.storage.MAX_BYTES", 1)
        with pytest.raises(StorageError):
            native.revoke("p1")
    with pytest.raises(StorageError):
        native.revoke("p1")
    assert owner.open().authenticate(Digest.of("alpha")) is not None


def test_staging_mode_and_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import mikrobi.identity_migration.file as adapter

    store = FileStore(str(tmp_path))
    owner = Owner(store)

    def stage(name: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if flags & os.O_CREAT:
            mode = 0o400
        return os.open(name, flags, mode, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(adapter, "os_open", stage)
        with pytest.raises(StorageError):
            owner.open(create=True)
    assert not list(tmp_path.iterdir())
    orphan = tmp_path / ".enrollments.next"
    orphan.write_bytes(b"unfinished")
    orphan.chmod(0o600)
    assert store.load() is None
    owner.migrated()
    assert not orphan.exists()


def test_interrupted_first_enrollment(owner: Owner, monkeypatch: pytest.MonkeyPatch) -> None:
    native = owner.open(create=True)

    def interrupt(expected: Snapshot | None, new: Snapshot) -> None:
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(owner.store, "replace", interrupt)
        with pytest.raises(StorageError):
            native.enroll("p1", ONE.board, credential("alpha"))
    restored = owner.open()
    assert restored.authenticate(Digest.of("alpha")) is None
    restored.enroll("p1", ONE.board, credential("alpha"))
    assert owner.open().authenticate(Digest.of("alpha")) is not None


def test_approval_cannot_undo_revocation(owner: Owner) -> None:
    def approve(device: Device, candidate: Credential) -> bool:
        if candidate.generation == 2:
            native.revoke("p1", through=3)
        return True

    native = NativeDirectory(
        Clocks(utc_ms=lambda: 10, monotonic_ms=lambda: 0),
        owner.store,
        HOMES,
        (ONE, TWO),
        approve,
        create=True,
    )
    native.enroll("p1", ONE.board, credential("alpha"))
    with pytest.raises(ValueError):
        native.rotate("p1", credential("beta", 2), 80)
    assert owner.open().authenticate(Digest.of("alpha")) is None


def test_identifiers_are_never_native_credentials(owner: Owner) -> None:
    native = NativeDirectory(
        Clocks(utc_ms=lambda: 10, monotonic_ms=lambda: 0),
        owner.store,
        HOMES,
        (ONE, TWO),
        lambda *_: True,
        create=True,
    )
    for label in ("", ONE.id, TWO.id, ONE.principal, TWO.household):
        with pytest.raises(ValueError):
            native.enroll("p1", ONE.board, credential(label))


@pytest.mark.parametrize("suffix", ["", "/", "//"])
def test_root_symlink_is_refused(tmp_path: Path, suffix: str) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    assert FileStore(f"{real}{suffix}").load() is None
    with pytest.raises(StorageError):
        FileStore(f"{link}{suffix}").load()


@pytest.mark.parametrize("write", [False, True], ids=["load", "replace"])
def test_external_directory_lock(tmp_path: Path, write: bool) -> None:
    store = FileStore(str(tmp_path))
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(StorageError):
            if write:
                store.replace(None, encode({}))
            else:
                store.load()
    finally:
        os.close(fd)
    assert store.load() is None
    store.replace(None, encode({}))


def test_missing_history_blocks_reopen() -> None:
    store = MemoryStore()
    row = [ONE.principal, ONE.board, [ONE.id, ONE.household], 1, 1, [], []]
    body = json.dumps([1, [row]], separators=(",", ":")).encode()
    store.replace(None, Snapshot(sha256(body).digest() + body))
    with pytest.raises(StorageError):
        Owner(store).open()


@pytest.mark.parametrize("field", [0, 1, 2], ids=["principal", "device", "household"])
@pytest.mark.parametrize("invalid", [1, "  "])
def test_decode_rejects_invalid_identifiers(field: int, invalid: object) -> None:
    ids: list[object] = [ONE.principal, ONE.id, ONE.household]
    ids[field] = invalid
    row = [ids[0], ONE.board, ids[1:], 1, 1, [], [Digest.of("alpha")._value.hex()]]
    body = json.dumps([1, [row]], separators=(",", ":")).encode()
    with pytest.raises(StorageError):
        decode(Snapshot(sha256(body).digest() + body))


def test_creation_keeps_its_own_snapshot() -> None:
    other = MemoryStore()
    Owner(other).migrated()
    newer = other.load()

    class InterleavedStore(MemoryStore):
        def replace(self, expected: Snapshot | None, new: Snapshot) -> None:
            super().replace(expected, new)
            if expected is None:
                assert newer is not None
                super().replace(new, newer)

    owner = Owner(InterleavedStore())
    created = owner.open(create=True)
    assert created.authenticate(Digest.of("alpha")) is None
    with pytest.raises(StorageError):
        created.enroll(ONE.principal, ONE.board, credential("alpha"))
    assert owner.open().authenticate(Digest.of("alpha")) is not None


@pytest.mark.parametrize("create", [False, True])
def test_open_redacts_storage_errors(create: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryStore()

    def fail(*args: object) -> None:
        raise OSError("synthetic private detail")

    monkeypatch.setattr(store, "replace" if create else "load", fail)
    with pytest.raises(StorageError) as error:
        Owner(store).open(create=create)
    assert "private" not in str(error.value)
    assert error.value.__suppress_context__


def test_fenced_rotation_precedes_lookup() -> None:
    owner = Owner(MemoryStore())
    stale = owner.migrated()
    owner.open().revoke("p1")
    with pytest.raises(StorageError):
        stale.revoke("p2")
    with pytest.raises(StorageError, match="reopen identity storage"):
        stale.rotate("unknown", credential("beta", 2), 25)
