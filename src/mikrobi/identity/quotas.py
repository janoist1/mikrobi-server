"""Usage budgets with reservations.

Rule: every method runs to completion on the one event loop thread and never awaits. Checking and
booking are therefore one atomic step, and concurrent tasks cannot oversubscribe a budget.
"""

from collections.abc import Callable
from dataclasses import dataclass

BUSY_RETRY_S = 5


@dataclass(frozen=True, slots=True)
class Quota:
    """`units` per window. Without a window, only released units come back, never used ones."""

    units: int
    window_ms: int | None = None

    def __post_init__(self) -> None:
        if type(self.units) is not int or self.units < 0:
            raise ValueError("quota units must be a nonnegative integer")
        if self.window_ms is not None and (type(self.window_ms) is not int or self.window_ms < 1):
            raise ValueError("a quota window must be a positive integer")


@dataclass(frozen=True, slots=True)
class Usage:
    """A copy of one account for the owner, as of its latest booking or quota change.

    `free` is negative only after the owner lowered the quota below what is already booked.
    """

    limit: int
    used: int
    reserved: int

    @property
    def free(self) -> int:
        return self.limit - self.used - self.reserved


class Budget:
    """One account. It never leaves the package, the owner gets a `Usage`.

    Inv: `used + reserved + free == quota.units`, and `reserved` is the sum of the open
    reservations. All times are monotonic.
    """

    def __init__(self, quota: Quota) -> None:
        self.quota = quota
        self.used = 0
        self.reserved = 0
        self._window_end: int | None = None

    @property
    def free(self) -> int:
        return self.quota.units - self.used - self.reserved

    def usage(self) -> Usage:
        return Usage(self.quota.units, self.used, self.reserved)

    def _ended(self, now_ms: int) -> bool:
        """No window is running, so the next booking starts one."""
        if self.quota.window_ms is None:
            return False
        return self._window_end is None or now_ms >= self._window_end

    def affords(self, units: int, now_ms: int) -> bool:
        """Changes nothing, so a refused booking cannot start a window."""
        used = 0 if self._ended(now_ms) else self.used
        return units <= self.quota.units - used - self.reserved

    def renew(self, now_ms: int) -> None:
        """A window starts with the first booking after the previous one ended.

        Post: usage of an ended window is forgotten, open reservations are carried over.
        """
        if self.quota.window_ms is not None and self._ended(now_ms):
            self.used = 0
            self._window_end = now_ms + self.quota.window_ms

    def change(self, quota: Quota, now_ms: int) -> None:
        """Replace the quota. Usage of a running window is never lost or forgotten sooner.

        Post: a new window length moves the end to the later of the old end and a full new window.
        Without a window the usage stays, and so does the old end, for a window set later. A first
        window starts now and keeps the usage so far. The same window leaves the end alone.
        """
        if self._ended(now_ms):
            self.used, self._window_end = 0, None
        old, self.quota = self.quota.window_ms, quota
        if quota.window_ms is None or old == quota.window_ms:
            return
        if old is None or self._window_end is not None:
            end = now_ms + quota.window_ms
            self._window_end = end if self._window_end is None else max(self._window_end, end)

    def wait_s(self, units: int, now_ms: int) -> int:
        """Retry hint: the window's end if only that can help, otherwise a short delay."""
        if self.quota.window_ms is None or self._window_end is None or self._ended(now_ms):
            return BUSY_RETRY_S
        if units <= self.quota.units - self.used:
            return BUSY_RETRY_S
        return max(1, (self._window_end - now_ms + 999) // 1000)


@dataclass(frozen=True, slots=True, eq=False)
class Reservation:
    """A handle, compared by identity. Copies and handles of another ledger settle nothing."""

    units: int


class Ledger:
    """Owns the open reservations. Each one is settled exactly once, by commit or by release."""

    def __init__(self, monotonic_ms: Callable[[], int]) -> None:
        self._clock = monotonic_ms
        self._open: dict[Reservation, tuple[Budget, ...]] = {}

    def reserve(self, units: int, *budgets: Budget) -> Reservation | None:
        """Pre: positive units, distinct budgets. Post: booked in all budgets, or None and in
        none of them."""
        if type(units) is not int or units < 1:
            raise ValueError("reserve a positive integer")
        now = self._clock()
        if not all(budget.affords(units, now) for budget in budgets):
            return None
        reservation = Reservation(units)
        self._open[reservation] = budgets
        for budget in budgets:
            budget.renew(now)
            budget.reserved += units
        return reservation

    def commit(self, reservation: Reservation, used: int | None = None) -> bool:
        """Charge the actual usage, by default all of it, and return the rest.

        Pre: usage within the reservation. Post: True for the call that settled it, False without
        any effect for every later one.
        """
        budgets = self._open.get(reservation)
        if budgets is None:
            return False
        used = reservation.units if used is None else used
        if type(used) is not int or not 0 <= used <= reservation.units:
            raise ValueError("usage must be within the reservation")
        now = self._clock()
        del self._open[reservation]
        for budget in budgets:
            budget.renew(now)
            budget.reserved -= reservation.units
            budget.used += used
        return True

    def release(self, reservation: Reservation) -> bool:
        """Return the whole reservation. Same contract as `commit`."""
        return self.commit(reservation, 0)

    def wait_s(self, units: int, *budgets: Budget) -> int:
        """Pre: `reserve` just refused these units. A window can end between the two calls."""
        now = self._clock()
        refusing = [budget for budget in budgets if not budget.affords(units, now)]
        return max((budget.wait_s(units, now) for budget in refusing), default=1)
