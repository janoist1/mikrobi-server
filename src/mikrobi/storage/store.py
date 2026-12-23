"""The file, its one thread and the rows of one place. The package contract states the rules."""

from asyncio import Event, get_running_loop
from collections import deque
from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from fcntl import LOCK_EX, LOCK_NB, flock
from os import O_CREAT, O_DIRECTORY, O_NOFOLLOW, O_RDONLY, O_RDWR, close, fstat, geteuid
from os import open as os_open
from sqlite3 import Connection, Error, connect

from mikrobi.identity.principals import Redacted, Scope
from mikrobi.storage.schema import MIGRATIONS

FILE = "mikrobi.sqlite3"
# A disk that hangs for this many writes loses the next ones instead of filling the memory.
MAX_WAITING = 256

type Value = str | int | bytes


class StorageError(Exception):
    """`reason` is a fixed word: a name of SQLite's own, FOLDER, IN_USE, SCHEMA or BUSY."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True, repr=False)
class Place(Redacted):
    """What owns a row. Unlike a Scope it means the same after a restart."""

    household: str
    device: str

    def __post_init__(self) -> None:
        if not all(isinstance(name, str) and name for name in (self.household, self.device)):
            raise ValueError("a place needs a household and a device")

    @classmethod
    def of(cls, scope: Scope) -> "Place":
        return cls(scope.household, scope.device)


class Rows:
    """The rows of one place in one transaction.

    Names and conditions are fixed text of the caller. Every value goes in as a parameter.
    """

    def __init__(self, connection: Connection, place: Place) -> None:
        self._connection = connection
        self._place = place.household, place.device

    def select(
        self, table: str, columns: str, where: str = "1", *values: Value, tail: str = ""
    ) -> list[tuple[Value, ...]]:
        """`tail` is for ORDER BY and LIMIT."""
        query = f"SELECT {columns} FROM {table} WHERE {_OURS} AND ({where}) {tail}"
        return self._connection.execute(query, (*self._place, *values)).fetchall()

    def insert(self, table: str, **row: Value) -> None:
        names = ", ".join(("household", "device", *row))
        marks = ", ".join("?" * (2 + len(row)))
        self._connection.execute(
            f"INSERT INTO {table} ({names}) VALUES ({marks})", (*self._place, *row.values())
        )

    def update(self, table: str, row: dict[str, Value], where: str, *values: Value) -> int:
        """How many rows it changed."""
        changes = ", ".join(f"{name} = ?" for name in row)
        query = f"UPDATE {table} SET {changes} WHERE {_OURS} AND ({where})"
        return self._connection.execute(query, (*row.values(), *self._place, *values)).rowcount

    def delete(self, table: str, where: str = "1", *values: Value) -> int:
        """How many rows it deleted."""
        query = f"DELETE FROM {table} WHERE {_OURS} AND ({where})"
        return self._connection.execute(query, (*self._place, *values)).rowcount


_OURS = "household = ? AND device = ?"


class Store:
    def __init__(
        self, pool: ThreadPoolExecutor, connection: Connection, failed: Callable[[str], None]
    ) -> None:
        self._pool = pool
        self._connection = connection
        self._failed = failed
        self._posted: deque[Future[None]] = deque()

    async def run[T](self, place: Place, work: Callable[[Rows], T]) -> T:
        loop = get_running_loop()
        return await loop.run_in_executor(self._pool, self._transact, place, work)

    def post(self, place: Place, work: Callable[[Rows], object]) -> None:
        while self._posted and self._posted[0].done():
            self._posted.popleft()
        if len(self._posted) >= MAX_WAITING:
            self._failed("BUSY")
        else:
            self._posted.append(self._pool.submit(self._attempt, place, work))

    def _attempt(self, place: Place, work: Callable[[Rows], object]) -> None:
        try:
            self._transact(place, work)
        except StorageError as error:
            self._failed(error.reason)
        except Exception:  # A fault of the work. Its text may quote.
            self._failed("WORK")

    def _transact[T](self, place: Place, work: Callable[[Rows], T]) -> T:
        return _transaction(self._connection, lambda: work(Rows(self._connection, place)))


@asynccontextmanager
async def opened(folder: str, failed: Callable[[str], None]) -> AsyncIterator[Store]:
    """`failed` gets the reason of each lost post(), on either thread."""
    loop, ended = get_running_loop(), Event()
    pool = ThreadPoolExecutor(1, "storage")
    try:
        lock, connection = await loop.run_in_executor(pool, _open, folder)
        try:
            yield Store(pool, connection, failed)
        finally:
            # Submitted and not awaited itself, so that a cancel cannot withdraw it.
            closing = pool.submit(_close, lock, connection)
            closing.add_done_callback(lambda _: loop.call_soon_threadsafe(ended.set))
            await ended.wait()
    finally:
        pool.shutdown(wait=False)


# On the thread of the store


def _open(folder: str) -> tuple[int, Connection]:
    try:
        lock = os_open(folder, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
    except OSError:
        raise StorageError("FOLDER") from None
    try:
        info = fstat(lock)
        if info.st_uid != geteuid() or info.st_mode & 0o7777 != 0o700:
            raise StorageError("FOLDER")
        try:
            flock(lock, LOCK_EX | LOCK_NB)
        except OSError:
            raise StorageError("IN_USE") from None
        try:
            # SQLite gives its journal the mode of this file.
            close(os_open(FILE, O_RDWR | O_CREAT | O_NOFOLLOW, 0o600, dir_fd=lock))
        except OSError:
            raise StorageError("FOLDER") from None
        return lock, _connect(f"{folder}/{FILE}")
    except BaseException:
        close(lock)
        raise


def _connect(path: str) -> Connection:
    try:
        connection = connect(path, isolation_level=None)
    except Error as error:
        raise _reason(error) from None
    try:
        # What is deleted is overwritten, a commit survives a power loss, and no text goes to
        # a temporary file elsewhere. The rollback journal suits a single connection.
        for setting in (
            "secure_delete = ON",
            "synchronous = EXTRA",
            "fullfsync = ON",  # Without it macOS leaves a commit in the cache of the drive.
            "temp_store = MEMORY",
        ):
            connection.execute(f"PRAGMA {setting}")
        _transaction(connection, lambda: _migrate(connection))
    except Error as error:
        connection.close()
        raise _reason(error) from None
    except BaseException:
        connection.close()
        raise
    return connection


def _migrate(connection: Connection) -> None:
    (version,) = connection.execute("PRAGMA user_version").fetchone()
    if version > len(MIGRATIONS):
        raise StorageError("SCHEMA")
    if version == len(MIGRATIONS):
        return  # A full disk does not stop a start.
    for statements in MIGRATIONS[version:]:
        for statement in statements:
            connection.execute(statement)
    connection.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")


def _transaction[T](connection: Connection, work: Callable[[], T]) -> T:
    try:
        connection.execute("BEGIN IMMEDIATE")
        result = work()
        connection.execute("COMMIT")
        return result
    except Error as error:
        raise _reason(error) from None
    finally:
        _undo(connection)


def _undo(connection: Connection) -> None:
    """After a commit there is nothing to undo. A full disk may have rolled back already."""
    try:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
    except Error:
        pass  # The first failure is the one to tell. The next BEGIN fails as long as this lasts.


def _reason(error: Error) -> StorageError:
    return StorageError(getattr(error, "sqlite_errorname", type(error).__name__))


def _close(lock: int, connection: Connection) -> None:
    try:
        connection.close()
    finally:
        close(lock)
