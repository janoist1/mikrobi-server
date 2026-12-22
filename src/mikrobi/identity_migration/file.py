"""One private directory per identity store. The owner controls its ancestors."""

from fcntl import LOCK_EX, LOCK_NB, flock
from os import (
    O_CREAT,
    O_DIRECTORY,
    O_EXCL,
    O_NOFOLLOW,
    O_NONBLOCK,
    O_RDONLY,
    O_WRONLY,
    close,
    fstat,
    fsync,
    geteuid,
    replace,
    unlink,
)
from os import open as os_open
from stat import S_ISREG

from mikrobi.identity.principals import Redacted
from mikrobi.identity_migration.storage import MAX_BYTES, Snapshot, StorageError, check_current

_STATE = "enrollments"
_STAGE = ".enrollments.next"


class FileStore(Redacted):
    """Pre: existing owner-only directory on a local POSIX filesystem.
    Post: file sync, same-directory replacement and directory sync before success.
    Inv: private regular files only. Staging data is never read as committed state.
    """

    def __init__(self, root: str) -> None:
        # A trailing slash makes the link an ancestor, outside O_NOFOLLOW's check.
        self._root = root.rstrip("/") or root

    def load(self) -> Snapshot | None:
        return self._access(None, None)

    def replace(self, expected: Snapshot | None, new: Snapshot) -> None:
        self._access(expected, new)

    def _access(self, expected: Snapshot | None, new: Snapshot | None) -> Snapshot | None:
        try:
            root = os_open(self._root, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
            try:
                info = fstat(root)
                if info.st_uid != geteuid() or info.st_mode & 0o7777 != 0o700:
                    raise StorageError("unsafe identity directory")
                flock(root, LOCK_EX | LOCK_NB)
                current = _read(root)
                if new is not None:
                    check_current(current, expected)
                    _publish(root, new)
                return current
            finally:
                close(root)
        except (OSError, ValueError):
            raise StorageError("identity storage unavailable") from None


def _read(root: int) -> Snapshot | None:
    try:
        fd = os_open(_STATE, O_RDONLY | O_NOFOLLOW | O_NONBLOCK, dir_fd=root)
    except FileNotFoundError:
        return None
    with open(fd, "rb") as stream:
        info = fstat(fd)
        if (
            not S_ISREG(info.st_mode)
            or info.st_uid != geteuid()
            or info.st_nlink != 1
            or info.st_mode & 0o7777 != 0o600
            or info.st_size > MAX_BYTES
        ):
            raise StorageError("unsafe identity file")
        return Snapshot(stream.read(MAX_BYTES + 1))


def _discard_stage(root: int) -> None:
    try:
        unlink(_STAGE, dir_fd=root)
    except FileNotFoundError:
        pass


def _publish(root: int, state: Snapshot) -> None:
    # Under the exclusive directory lock a leftover stage can only be abandoned.
    _discard_stage(root)
    fd = os_open(_STAGE, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600, dir_fd=root)
    try:
        with open(fd, "wb") as stream:
            if fstat(fd).st_mode & 0o7777 != 0o600:
                raise StorageError("unsafe staging permissions")
            stream.write(state._data)
            stream.flush()
            fsync(fd)
        replace(_STAGE, _STATE, src_dir_fd=root, dst_dir_fd=root)
        fsync(root)
    finally:
        _discard_stage(root)
