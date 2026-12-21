"""UTC may be adjusted at any time: it revives no credential and touches no duration."""

import pytest

from mikrobi.identity.admission import (
    Admission,
    Denial,
    Reason,
)
from tests.sv_005.service import LISTENER, ORIGIN, SECRET, UPGRADE, Service


def test_expired_overlap_stays_expired_after_a_rollback() -> None:
    service = Service()
    old = f"{SECRET}-robot-0"
    service.rotate("new", 2, overlap=1_000)
    service.utc += 999
    assert service.bearer(old) == 101
    service.utc += 1
    assert service.bearer(old) == 401
    for back in (1, 1_000):
        service.utc -= back
        assert service.bearer(old) == 401
        assert service.bearer("new") == (101 if back == 1 else 401)  # Before its own start.
    service.utc += 1
    assert service.bearer("new") == 101


@pytest.mark.parametrize("observer", ["unknown", "missing", "sim", "rotation"])
def test_any_authentication_or_rotation_observes_an_expiry(observer: str) -> None:
    """The expired credential itself does not have to be presented."""
    service = Service()
    service.rotate("new", 2, overlap=1_000)
    service.utc += 1_000
    if observer == "rotation":
        service.rotate("newer", 3, overlap=5_000)
    elif observer == "missing":
        service.access.admit(LISTENER, "GET", "/mikrobi/v1/", UPGRADE)
    else:
        service.bearer(f"{SECRET}-{observer}")
    service.utc -= 1
    assert service.bearer(f"{SECRET}-robot-0") == 401


def test_immediate_cutoff_survives_a_rollback() -> None:
    service = Service()
    service.rotate("new", 2, overlap=0)
    service.utc -= 1
    assert service.bearer(f"{SECRET}-robot-0") == 401


def test_forward_jump_ends_the_overlap_and_spares_the_current_credential() -> None:
    service = Service()
    service.rotate("new", 2, overlap=1_000)
    service.utc += 100_000
    assert service.bearer("new") == 101
    service.utc -= 100_000
    assert service.bearer(f"{SECRET}-robot-0") == 401
    assert service.bearer("new") == 101


@pytest.mark.parametrize("jump", [-10_000, 10_000])
def test_utc_adjustments_touch_neither_grants_nor_windows(jump: int) -> None:
    service = Service(device=1)
    service.admitted()
    service.grant("g1"), service.grant("g2")
    service.utc += jump
    assert service.connect() == Denial(Reason.QUOTA, 60)
    origin = "origin", ORIGIN
    service.now += 4_999
    assert isinstance(service.visit(origin, ("cookie", "mikrobi_demo=g1")), Admission)
    service.now += 1
    service.utc -= jump
    assert service.visit(origin, ("cookie", "mikrobi_demo=g2")) == Denial(Reason.GRANT)
    service.now += 55_000
    assert isinstance(service.connect(), Admission)
