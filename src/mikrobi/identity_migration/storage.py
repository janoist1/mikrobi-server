"""Private, single-writer snapshots. Neither adapter accepts plaintext credentials."""

from hashlib import sha256
from hmac import compare_digest
from json import dumps, loads
from typing import Protocol

from mikrobi.identity.credentials import Credential, Digest, require_integers
from mikrobi.identity.directory import _Enrollment
from mikrobi.identity.principals import Board, Redacted

MAX_BYTES = 4 * 1024 * 1024


def valid_identifier(value: object) -> bool:
    return type(value) is str and bool(value.strip())


class StorageError(Exception):
    """Stop admission and reopen under exclusive ownership before retrying."""


class Snapshot(Redacted):
    """Opaque to the owner. Only storage and the native directory handle the bytes."""

    __slots__ = ("_data",)

    def __init__(self, data: bytes) -> None:
        self._data = data

    def __reduce_ex__(self, protocol: object) -> str:
        raise TypeError("private identity state")


class Store(Protocol):
    """Pre: one owner per private root. None means never initialized.
    Post: load returns a whole snapshot. Replace commits only against the expected
    snapshot. On interruption either version can be visible, never a partial one.
    Inv: no implicit reset on read, version, permission or durability failure.
    """

    def load(self) -> Snapshot | None: ...

    def replace(self, expected: Snapshot | None, new: Snapshot) -> None: ...


def check_current(current: Snapshot | None, expected: Snapshot | None) -> None:
    if current is None or expected is None:
        if current is expected:
            return
    elif compare_digest(current._data, expected._data):
        return
    raise StorageError("identity state changed")


class MemoryStore(Redacted):
    """Single-owner double with the same compare-and-replace contract as disk."""

    def __init__(self) -> None:
        self._state: Snapshot | None = None

    def load(self) -> Snapshot | None:
        return self._state

    def replace(self, expected: Snapshot | None, new: Snapshot) -> None:
        check_current(self._state, expected)
        self._state = new


def encode(records: dict[str, _Enrollment]) -> Snapshot:
    """The only codec for SV-005 private fields. The checksum detects torn or corrupt data."""
    rows = []
    for record in records.values():
        active = [
            [c.digest._value.hex(), c.generation, c.from_ms, c.until_ms] for c in record.active
        ]
        rows.append(
            [
                record.principal,
                record.board.value,
                record.bound,
                record.epoch,
                record.newest,
                active,
                [d._value.hex() for d in record.retired],
            ]
        )
    body = dumps([1, rows], separators=(",", ":")).encode()
    data = sha256(body).digest() + body
    if len(data) > MAX_BYTES:
        raise StorageError("identity storage full")
    return Snapshot(data)


def decode(state: Snapshot) -> dict[str, _Enrollment]:
    """Fail closed on version drift, corruption or an impossible enrollment."""
    data = state._data
    body = data[32:]
    if len(data) > MAX_BYTES or not compare_digest(data[:32], sha256(body).digest()):
        raise StorageError("invalid identity snapshot")
    records: dict[str, _Enrollment] = {}
    seen: set[bytes] = set()

    def digest(value: str) -> Digest:
        raw = bytes.fromhex(value)
        if raw in seen:
            raise ValueError
        seen.add(raw)
        return Digest(raw)

    try:
        version, rows = loads(body)
        if type(version) is not int or version != 1:
            raise ValueError
        for name, board, binding, epoch, newest, active, retired in rows:
            device, home = binding
            if not all(valid_identifier(key) for key in (name, device, home)):
                raise ValueError
            if not active and not retired:
                raise ValueError
            require_integers(epoch, newest)
            if name in records or epoch < 1 or newest < 1:
                raise ValueError
            live = [Credential(digest(d), g, start, end) for d, g, start, end in active]
            previous = 0
            for c in live:
                if not previous < c.generation <= newest:
                    raise ValueError
                previous = c.generation
            records[name] = _Enrollment(
                name,
                Board(board),
                live,
                [digest(d) for d in retired],
                newest,
                epoch,
                (device, home),
            )
        # Canonical round trip also rejects wrong container types and alternate encodings.
        check_current(encode(records), state)
    except (ValueError, TypeError, RecursionError):
        raise StorageError("invalid identity snapshot") from None
    return records
