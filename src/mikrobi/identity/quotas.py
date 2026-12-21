"""Usage budgets with reservations.

Rule: every method runs to completion on the one event loop thread and never awaits. Checking and
booking are therefore one atomic step, and concurrent tasks cannot oversubscribe a budget.
"""

from collections.abc import Callable
from dataclasses import dataclass

BUSY_RETRY_S = 5


@dataclass(frozen=True, slots=True)
class Quota:
    """`units` per window. Without a window the units come back only by release."""

    units: int
    window_ms: int | None = None

    def __post_init__(self) -> None:
        if type(self.units) is not int or self.units < 0:
            raise ValueError("quota units must be a nonnegative integer")
        if self.window_ms is not None and (type(self.window_ms) is not int or self.window_ms < 1):
            raise ValueError("a quota window must be a positive integer")


class Budget:
    """One account.

    Inv: `used + reserved + free == quota.units`, and `reserved` is the sum of the open
    reservations. `free` is negative only after the owner lowered the quota below what is already
    booked. The values are as of the latest booking.
    """

    def __init__(self, quota: Quota) -> None:
        self.quota = quota
        self.used = 0
        self.reserved = 0
        self._window_end: int | None = None

    @property
    def free(self) -> int:
        return self.quota.units - self.used - self.reserved

    def renew(self, now_ms: int) -> None:
        """A window starts with the first booking after the previous one ended.

        Post: usage of an ended window is forgotten, open reservations are carried over. A clock
        that steps back refunds nothing.
        """
        if self.quota.window_ms is None:
            return
        if self._window_end is None or now_ms >= self._window_end:
            self.used = 0
            self._window_end = now_ms + self.quota.window_ms

    def wait_s(self, units: int, now_ms: int) -> int:
        """Retry hint: the window's end if only that can help, otherwise a short delay."""
        if self._window_end is None or units <= self.quota.units - self.used:
            return BUSY_RETRY_S
        return max(1, (self._window_end - now_ms + 999) // 1000)


@dataclass(frozen=True, slots=True, eq=False)
class Reservation:
    """A handle, compared by identity. Copies and handles of another ledger settle nothing."""

    units: int


class Ledger:
    """Owns the open reservations. Each one is settled exactly once, by commit or by release."""

    def __init__(self, clock: Callable[[], int]) -> None:
        self._clock = clock
        self._open: dict[Reservation, tuple[Budget, ...]] = {}

    def reserve(self, units: int, *budgets: Budget) -> Reservation | None:
        """Pre: positive units, distinct budgets. Post: booked in all budgets, or None and in
        none of them."""
        if type(units) is not int or units < 1:
            raise ValueError("reserve a positive integer")
        now = self._clock()
        for budget in budgets:
            budget.renew(now)
        if any(units > budget.free for budget in budgets):
            return None
        reservation = Reservation(units)
        self._open[reservation] = budgets
        for budget in budgets:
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
        """Pre: `reserve` just refused these units."""
        now = self._clock()
        return max(budget.wait_s(units, now) for budget in budgets if units > budget.free)
