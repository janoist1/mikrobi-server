"""Quotas, their windows and the limits of the service."""

import copy
from typing import Any

import pytest

from mikrobi.identity.admission import (
    Admission,
    Denial,
    Limits,
    Reason,
)
from mikrobi.identity.directory import Device
from mikrobi.identity.principals import Board
from mikrobi.identity.quotas import BUSY_RETRY_S, Budget, Ledger, Quota, Reservation
from tests.sv_005.service import ORIGIN, Service


def test_device_household_and_demo_quotas_are_separate() -> None:
    service = Service(robots=2, device=2, household=3)
    service.admitted("robot-0"), service.admitted("robot-0")
    assert service.connect("robot-0") == Denial(Reason.QUOTA, 60)  # Its own quota.
    service.admitted("robot-1")
    assert service.connect("robot-1") == Denial(Reason.QUOTA, 60)  # The household's.
    service.admitted("sim")  # Another household does not notice.
    service.grant("g")
    assert isinstance(service.visit(("origin", ORIGIN), ("cookie", "mikrobi_demo=g")), Admission)
    assert service.access.inspect_usage().demo.reserved == 1


def test_retry_hint_names_the_window_only_if_waiting_for_it_helps() -> None:
    service = Service(device=2)
    session = service.admitted()
    held = service.access.reserve_usage(session, 1)
    assert held and service.connect() == Denial(Reason.QUOTA, BUSY_RETRY_S)
    service.access.settle_usage(held, 1)
    service.now += 59_001
    assert service.connect() == Denial(Reason.QUOTA, 1)
    service.now += 999
    assert isinstance(service.connect(), Admission)


def test_lowered_quota_blocks_until_the_window_ends() -> None:
    service = Service(device=3)
    service.admitted(), service.admitted()
    lowered = Quota(1, 60_000)
    service.directory.put_device(Device("robot-0", "north", "robot-0", Board.T25S, lowered))
    session = service.connect()
    assert isinstance(session, Denial) and session.reason is Reason.QUOTA
    service.now += 60_000
    assert isinstance(service.connect(), Admission)


@pytest.mark.parametrize("units", [0, -1, 1.0, float("nan"), True, "1", None])
def test_malformed_units_are_rejected_without_effect(units: Any) -> None:
    budget, ledger = Budget(Quota(5)), Ledger(lambda: 0)
    with pytest.raises(ValueError):
        ledger.reserve(units, budget)
    held = ledger.reserve(2, budget)
    assert held
    if units not in (0, None):
        with pytest.raises(ValueError):
            ledger.commit(held, units)
        assert (budget.used, budget.reserved) == (0, 2)
    with pytest.raises(ValueError):
        ledger.commit(held, 3)
    assert ledger.release(held) and budget.free == 5
    if units != 0:
        with pytest.raises(ValueError):
            Quota(units)
    if units is not None:
        with pytest.raises(ValueError):
            Quota(1, units)


def test_foreign_and_copied_handles_settle_nothing() -> None:
    budget, ledger, other = Budget(Quota(5)), Ledger(lambda: 0), Ledger(lambda: 0)
    held = ledger.reserve(2, budget)
    assert held and not other.release(held)
    assert not ledger.release(copy.copy(held)) and not ledger.release(Reservation(2))
    assert budget.reserved == 2


@pytest.mark.parametrize(
    "before, after, ends_at",
    [
        (60_000, 120_000, 130_000),  # Longer: a full new window from the change on.
        (60_000, 10_000, 60_000),  # Shorter: not before the old end.
        (60_000, 55_000, 65_000),  # Shorter, but a full new window ends later.
        (60_000, 60_000, 60_000),  # The same: an unrelated update does not move the end.
        (None, 30_000, 40_000),  # The first window starts at the change.
    ],
)
@pytest.mark.parametrize("origin", [0, -500_000, 10**12])  # A monotonic clock starts anywhere.
def test_window_change_never_loses_usage(
    before: int | None, after: int, ends_at: int, origin: int
) -> None:
    """The quota is exhausted at the origin, the owner changes it 10,000 later."""
    now = origin
    budget, ledger = Budget(Quota(1, before)), Ledger(lambda: now)
    used = ledger.reserve(1, budget)
    assert used and ledger.commit(used)
    now = origin + 10_000
    budget.change(Quota(1, after), now)
    assert budget.used == 1
    now = origin + ends_at - 1
    assert ledger.reserve(1, budget) is None
    now = origin + ends_at
    assert ledger.reserve(1, budget)


def test_removing_the_window_keeps_usage_until_a_new_window_ends() -> None:
    now = 0
    budget, ledger = Budget(Quota(1, 1_000)), Ledger(lambda: now)
    used = ledger.reserve(1, budget)
    assert used and ledger.commit(used)
    now = 999
    budget.change(Quota(1), now)
    now = 10**6
    assert ledger.reserve(1, budget) is None
    budget.change(Quota(1, 1_000), now)
    now += 999
    assert ledger.reserve(1, budget) is None
    now += 1
    assert ledger.reserve(1, budget)


def test_removing_and_restoring_a_window_keeps_its_end() -> None:
    now = 0
    budget, ledger = Budget(Quota(1, 60_000)), Ledger(lambda: now)
    used = ledger.reserve(1, budget)
    assert used and ledger.commit(used)
    budget.change(Quota(1), 10_000)
    budget.change(Quota(1, 10_000), 11_000)
    now = 59_999
    assert ledger.reserve(1, budget) is None
    now = 60_000
    assert ledger.reserve(1, budget)


def test_a_window_that_ends_before_the_hint_still_gives_one() -> None:
    now = 0
    budget, ledger = Budget(Quota(1, 60_000)), Ledger(lambda: now)
    used = ledger.reserve(1, budget)
    assert used and ledger.commit(used)
    now = 59_999
    assert ledger.reserve(1, budget) is None
    now = 60_000
    assert ledger.wait_s(1, budget) == 1


def test_a_refused_booking_starts_no_window() -> None:
    now = 0
    device, household, ledger = Budget(Quota(1, 60_000)), Budget(Quota(1)), Ledger(lambda: now)
    held = ledger.reserve(1, household)
    assert held and ledger.reserve(1, device, household) is None
    assert ledger.wait_s(1, device, household) == BUSY_RETRY_S
    now = 59_000
    assert ledger.release(held)
    used = ledger.reserve(1, device)
    assert used and ledger.commit(used)
    now = 60_000
    assert ledger.reserve(1, device) is None


def test_an_ended_window_is_not_extended() -> None:
    now = 0
    budget, ledger = Budget(Quota(1, 1_000)), Ledger(lambda: now)
    used = ledger.reserve(1, budget)
    assert used and ledger.commit(used)
    now = 1_000
    budget.change(Quota(1, 5_000), now)
    assert ledger.reserve(1, budget)


@pytest.mark.parametrize(
    "field", ["device_slots", "demo_slots", "demo_grants", "demo_grant_ttl_ms"]
)
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, 1.0, "1", None, -1, 10**9])
def test_limits_are_validated(field: str, bad: Any) -> None:
    good: dict[str, Any] = {
        "device_slots": 0,
        "demo_slots": 0,
        "demo_quota": Quota(0),
        "demo_grants": 0,
        "demo_grant_ttl_ms": 1,
    }
    Limits(**good)
    with pytest.raises(ValueError):
        Limits(**good | {field: bad})
    with pytest.raises(ValueError):
        Limits(**good | {"demo_grant_ttl_ms": 0})
    with pytest.raises(TypeError):
        Limits(**good | {"demo_quota": bad})
