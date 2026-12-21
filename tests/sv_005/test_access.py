"""Properties that a random walk does not state clearly: races, redaction, types, bad input."""

import asyncio
import copy
import inspect
import logging
import pickle
from collections.abc import Callable
from dataclasses import FrozenInstanceError, asdict
from hmac import compare_digest
from typing import Any

import pytest
from mypy import api

from mikrobi.identity import admission, credentials, directory, quotas
from mikrobi.identity.admission import (
    AccessControl,
    Admission,
    DemoListener,
    Denial,
    DeviceListener,
    Limits,
    Reason,
    hello_board_matches,
)
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Device, Directory, Household
from mikrobi.identity.principals import Board, DemoPrincipal, RobotPrincipal, Scope, SimPrincipal
from mikrobi.identity.quotas import BUSY_RETRY_S, Budget, Ledger, Quota, Reservation

HOST, ORIGIN = "robot.test", "https://demo.test"
SECRET = "synthetic-secret-token"
LISTENER = DeviceListener(HOST, frozenset(Board))
DEMO = DemoListener(HOST, ORIGIN)
UPGRADE = [("host", HOST), ("upgrade", "websocket"), ("sec-websocket-protocol", "mikrobi.v1")]
FOREVER = 10**9


class Service:
    """`robots` principals named robot-0 and so on, all in one household, plus a sim in another."""

    def __init__(self, robots: int = 1, slots: int = 8, device: int = 9, household: int = 9):
        self.now = 1_000
        self.directory = Directory()
        limits = Limits(slots, 2, Quota(4, 60_000), 8, 5_000)
        self.access = AccessControl(self.directory, limits, lambda: self.now)
        self.device_quota, self.home = Quota(device, 60_000), Quota(household, 60_000)
        self.directory.put_household(Household("north", frozenset({"north-tools"}), self.home))
        self.directory.put_household(Household("south", frozenset({"south-tools"}), self.home))
        for index in range(robots):
            self.enroll(f"robot-{index}", "north", Board.T25S)
        self.enroll("sim", "south", Board.SIM)

    def enroll(self, name: str, household: str, board: Board) -> None:
        self.directory.put_device(Device(name, household, name, board, self.device_quota))
        credential = Credential(Digest.of(f"{SECRET}-{name}"), 1, 0, FOREVER)
        self.directory.enroll(name, board, credential)

    def connect(self, name: str = "robot-0", *extra: tuple[str, str]) -> Admission | Denial:
        headers = [*UPGRADE, ("authorization", f"Bearer {SECRET}-{name}"), *extra]
        return self.access.admit(LISTENER, "GET", "/mikrobi/v1/", headers)

    def admitted(self, name: str = "robot-0") -> Admission:
        got = self.connect(name)
        assert isinstance(got, Admission) and self.access.commit(got)
        return got

    def grant(self, secret: str) -> Denial | None:
        return self.access.open_demo_session(
            DEMO,
            "POST",
            "/mikrobi/v1/demo/session",
            [("host", HOST), ("origin", ORIGIN)],
            challenge_passed=True,
            grant=Digest.of(secret),
        )

    def visit(self, *headers: tuple[str, str]) -> Admission | Denial:
        return self.access.admit(DEMO, "GET", "/mikrobi/v1/demo/", [*UPGRADE, *headers])


# Races on the one event loop


def test_no_operation_can_be_interrupted() -> None:
    """The atomicity rule: nothing in the package is a coroutine, so no task runs in between."""
    for module in (admission, credentials, directory, quotas):
        for owner in [module, *vars(module).values()]:
            if inspect.ismodule(owner) or inspect.isclass(owner):
                for value in vars(owner).values():
                    assert not inspect.iscoroutinefunction(value)
                    assert not inspect.isasyncgenfunction(value)


@pytest.mark.asyncio
@pytest.mark.parametrize("round_", range(20))
async def test_racing_reservations_never_oversubscribe(round_: int) -> None:
    budget, wide = Budget(Quota(5, 60_000)), Budget(Quota(50, 60_000))
    ledger, granted, most = Ledger(lambda: 0), 0, 0

    async def worker(index: int) -> None:
        nonlocal granted, most
        for step in range(4):
            reservation = ledger.reserve(1 + index % 2, wide, budget)
            await asyncio.sleep(0)
            if reservation is None:
                continue
            most = max(most, budget.reserved)
            assert 0 <= budget.free and budget.used + budget.reserved + budget.free == 5
            for _ in range((index + step + round_) % 3):
                await asyncio.sleep(0)
            used = (index + round_) % 2 if index + step > 8 else 0
            results = [ledger.commit(reservation, used), ledger.release(reservation)]
            assert results == [True, False]
            granted += used

    async with asyncio.TaskGroup() as group:
        for index in range(12):
            group.create_task(worker(index))
    assert most == 5  # The race did fill the budget.
    assert (budget.used, budget.reserved) == (granted, 0) == (wide.used, wide.reserved)


@pytest.mark.asyncio
async def test_racing_connections_share_the_last_slots() -> None:
    service = Service(robots=6, slots=2)
    outcomes: list[int] = []

    async def connect(name: str) -> None:
        await asyncio.sleep(0)
        got = service.connect(name)
        await asyncio.sleep(0)
        outcomes.append(got.status if isinstance(got, Denial) else 101)

    async with asyncio.TaskGroup() as group:
        for index in range(6):
            group.create_task(connect(f"robot-{index}"))
    assert sorted(outcomes) == [101, 101, 503, 503, 503, 503]
    assert service.access.device_slots.free == 0


def test_a_late_release_does_not_free_the_slot_of_the_replacement() -> None:
    service = Service(slots=1)
    old, new = service.admitted(), service.admitted()
    assert not service.access.is_current(old) and service.access.is_current(new)
    assert not service.access.release(old)
    assert service.access.device_slots.free == 0
    assert service.access.release(new) and not service.access.release(new)
    assert service.access.device_slots.free == 1


def test_a_refused_replacement_leaves_the_old_session_alone() -> None:
    service = Service(device=1)
    old = service.admitted()
    denied = service.connect()
    assert isinstance(denied, Denial) and denied.status == 429
    assert service.access.is_current(old)


# Quotas


def test_device_household_and_demo_quotas_are_separate() -> None:
    service = Service(robots=2, device=2, household=3)
    service.admitted("robot-0"), service.admitted("robot-0")
    assert service.connect("robot-0") == Denial(Reason.QUOTA, 60)  # Its own quota.
    service.admitted("robot-1")
    assert service.connect("robot-1") == Denial(Reason.QUOTA, 60)  # The household's.
    service.admitted("sim")  # Another household does not notice.
    service.grant("g")
    assert isinstance(service.visit(("origin", ORIGIN), ("cookie", "mikrobi_demo=g")), Admission)
    assert service.access.demo_budget.reserved == 1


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


def test_clock_that_steps_back_refunds_nothing() -> None:
    service = Service(device=1)
    service.admitted()
    service.now -= 500
    assert isinstance(service.connect(), Denial)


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


# Isolation, types and revocation


def test_households_see_only_their_own_frozen_policy() -> None:
    service = Service()
    robot, sim = service.admitted("robot-0").principal, service.admitted("sim").principal
    assert isinstance(robot, RobotPrincipal) and robot.features == {"north-tools"}
    assert isinstance(sim, SimPrincipal) and sim.features == {"south-tools"}
    service.directory.put_household(Household("south", frozenset({"new"}), service.home))
    assert sim.features == {"south-tools"} and robot.features == {"north-tools"}
    with pytest.raises(FrozenInstanceError):
        robot.features = sim.features  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        robot.scope.household = "south"  # type: ignore[misc]
    reachable = repr(robot) + repr(service.connect("robot-0"))
    assert "south" not in reachable


@pytest.mark.parametrize("bad", [{"tools"}, ["tools"], "tools"])
def test_mutable_policy_values_are_refused(bad: Any) -> None:
    with pytest.raises(TypeError):
        Household("north", bad, Quota(1))
    with pytest.raises(TypeError):
        DeviceListener(HOST, bad)


def test_demo_principal_is_no_device_principal(tmp_path: Any) -> None:
    source = tmp_path / "crossover.py"
    source.write_text(
        "from mikrobi.identity.principals import *\n"
        "def bind(principal: DevicePrincipal) -> Scope:\n    return principal.scope\n"
        "def move(principal: RobotPrincipal) -> None: ...\n"
        "scope = Scope('p', 'd', 'h', 1)\n"
        "bind(RobotPrincipal(scope, frozenset()))\n"
        "bind(DemoPrincipal())\n"
        "move(SimPrincipal(scope, frozenset()))\n"
    )
    output, _, status = api.run(["--strict", "--config-file", "pyproject.toml", str(source)])
    assert status == 1 and output.count("error:") == 2, output
    assert ":7: error: Argument 1" in output and ":8: error: Argument 1" in output
    assert not hasattr(DemoPrincipal(), "scope") and not hasattr(DemoPrincipal(), "features")


def test_forged_admissions_are_never_current() -> None:
    service = Service()
    real = service.admitted()
    for forged in (Admission(real.principal), copy.copy(real), Admission(DemoPrincipal())):
        assert not service.access.is_current(forged)
        assert service.access.reserve_usage(forged, 1) is None
        assert not service.access.commit(forged) and not service.access.release(forged)


def test_a_binding_that_returns_does_not_revive_old_scopes() -> None:
    """RES-2 and ADM-6: principal, device and household are equal again, the epoch is not."""
    service = Service()
    session = service.admitted()
    old = session.principal
    assert isinstance(old, RobotPrincipal)
    for household in ("south", "north"):
        moved = Device("robot-0", household, "robot-0", Board.T25S, service.device_quota)
        service.directory.put_device(moved)
    new = service.admitted().principal
    assert isinstance(new, RobotPrincipal)
    assert (new.scope.device, new.scope.household) == (old.scope.device, old.scope.household)
    assert new.scope != old.scope
    assert service.directory.holds(new.scope) and not service.directory.holds(old.scope)
    assert not service.access.is_current(session)


def test_revoked_secret_cannot_come_back() -> None:
    service = Service()
    service.directory.revoke("robot-0")
    for name in ("robot-0", "sim"):
        with pytest.raises(ValueError, match="enrolled before"):
            reused = Credential(Digest.of(f"{SECRET}-robot-0"), 9, 0, FOREVER)
            service.directory.rotate(name, reused, FOREVER)
    with pytest.raises(ValueError, match="must increase"):
        service.directory.rotate("robot-0", Credential(Digest.of("n"), 1, 0, FOREVER), 0)
    service.directory.revoke("robot-0", through=7)
    with pytest.raises(ValueError, match="must increase"):
        service.directory.rotate("robot-0", Credential(Digest.of("n"), 7, 0, FOREVER), 0)
    assert service.connect() == Denial(Reason.CREDENTIAL)


def test_owner_mistakes_are_refused_without_names() -> None:
    service = Service()
    fresh = Credential(Digest.of("n"), 2, 0, FOREVER)
    actions: list[Callable[[], object]] = [
        lambda: service.directory.enroll("robot-0", Board.T25S, fresh),
        lambda: service.directory.enroll("visitor", "web", fresh),  # type: ignore[arg-type]
        lambda: service.directory.revoke("stranger"),
        lambda: service.directory.revoke("robot-0", float("nan")),  # type: ignore[arg-type]
        lambda: service.directory.rotate("robot-0", fresh, float("nan")),  # type: ignore[arg-type]
        lambda: Credential(Digest.of("n"), 0, 0, FOREVER),
        lambda: Credential(Digest.of("n"), 1, 0, float("inf")),  # type: ignore[arg-type]
        lambda: Digest(b"short"),
    ]
    for action in actions:
        with pytest.raises(ValueError) as error:
            action()
        assert not any(name in str(error.value) for name in ("robot-0", "stranger", "visitor"))
    assert isinstance(service.connect(), Admission)


# Untrusted requests


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        f"bearer {SECRET}-robot-0",
        f"Basic {SECRET}-robot-0",
        f"{SECRET}-robot-0",
        f"Bearer  {SECRET}-robot-0",
        f"Bearer {SECRET}-robot-0 ",
        f"Bearer {SECRET}-robot-1",
        "Bearer \udcff\u0151",
    ],
)
def test_malformed_authorization_is_401(header: str | None) -> None:
    service = Service()
    headers = [*UPGRADE, *([("authorization", header)] if header is not None else [])]
    got = service.access.admit(LISTENER, "GET", "/mikrobi/v1/", headers)
    assert got == Denial(Reason.CREDENTIAL)


@pytest.mark.parametrize("second", [f"Bearer {SECRET}-robot-0", "Bearer other"])
def test_repeated_security_headers_are_refused(second: str) -> None:
    service = Service()
    assert service.connect("robot-0", ("Authorization", second)) == Denial(Reason.CREDENTIAL)
    assert service.connect("robot-0", ("Host", HOST)) == Denial(Reason.ROUTE)
    service.grant("g")
    origin, cookie = ("origin", ORIGIN), ("cookie", "mikrobi_demo=g")
    assert service.visit(origin, origin, cookie) == Denial(Reason.ORIGIN)
    assert service.visit(origin, cookie, cookie) == Denial(Reason.GRANT)
    assert service.visit(origin, ("cookie", "mikrobi_demo=g; mikrobi_demo=x")).status == 401  # type: ignore[union-attr]
    assert isinstance(service.visit(origin, ("cookie", "a=b; mikrobi_demo=g")), Admission)


def test_claimed_identity_changes_nothing() -> None:
    service = Service()
    claims = [(name, "sim") for name in ("device-id", "client-id", "x-household", "x-real-ip")]
    got = service.connect("robot-0", *claims, ("cookie", "mikrobi_demo=g"))
    assert isinstance(got, Admission) and isinstance(got.principal, RobotPrincipal)
    assert (got.principal.scope.device, got.principal.scope.household) == ("robot-0", "north")
    hello = {"board": "t25s", "device_id": "sim", "household": "south", "mac": "sim"}
    assert hello_board_matches(got.principal, hello)
    for board in ("sim", "web", "T25S", None, 1, ["t25s"]):
        assert not hello_board_matches(got.principal, hello | {"board": board})
    assert not hello_board_matches(got.principal, {})
    assert hello_board_matches(DemoPrincipal(), {"board": "web"})


def test_demo_and_device_routes_do_not_cross() -> None:
    service = Service()
    service.grant("g")
    headers = [*UPGRADE, ("origin", ORIGIN), ("cookie", "mikrobi_demo=g")]
    headers += [("authorization", f"Bearer {SECRET}-robot-0")]
    for listener, path in ((DEMO, "/mikrobi/v1/"), (LISTENER, "/mikrobi/v1/demo/")):
        assert service.access.admit(listener, "GET", path, headers) == Denial(Reason.ROUTE)
    session = "/mikrobi/v1/demo/session"
    for host, method, target, reason in (
        ("other.test", "POST", session, Reason.ROUTE),
        (HOST, "GET", session, Reason.ROUTE),
        (HOST, "POST", "/mikrobi/v1/demo/", Reason.ROUTE),
        (HOST, "POST", f"{session}?grant=g", Reason.QUERY),
    ):
        issued = service.access.open_demo_session(
            DEMO,
            method,
            target,
            [("host", host), ("origin", ORIGIN)],
            challenge_passed=True,
            grant=Digest.of("g2"),
        )
        assert issued == Denial(reason)
    one = service.access.admit(DEMO, "GET", "/mikrobi/v1/demo/", headers)
    service.grant("g2")
    two = service.visit(("origin", ORIGIN), ("cookie", "mikrobi_demo=g2"))
    assert isinstance(one, Admission) and isinstance(two, Admission)
    assert one.principal != two.principal  # Two visitors never share a key.


@pytest.mark.parametrize("passed", [False, None, 1, "true"])
def test_only_a_passed_challenge_issues_a_grant(passed: Any) -> None:
    service = Service()
    got = service.access.open_demo_session(
        DEMO,
        "POST",
        "/mikrobi/v1/demo/session",
        [("host", HOST), ("origin", ORIGIN)],
        challenge_passed=passed,
        grant=Digest.of("g"),
    )
    assert got == Denial(Reason.CHALLENGE)
    cookie = "cookie", "mikrobi_demo=g"
    assert service.visit(("origin", ORIGIN), cookie) == Denial(Reason.GRANT)


# Secrets


def test_all_credential_failures_look_alike() -> None:
    service = Service(robots=3)
    unknown = service.connect("nobody")
    service.directory.revoke("robot-1")
    fresh = Credential(Digest.of("n"), 2, 0, FOREVER)
    service.directory.rotate("robot-2", fresh, overlap_until_ms=service.now)
    assert unknown == service.connect("robot-1") == service.connect("robot-2")
    assert unknown == Denial(Reason.CREDENTIAL)


def test_every_digest_is_compared_in_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """No early exit: the first, the last and an unknown credential cost the same comparisons."""
    service, compared = Service(robots=3), 0
    second = Credential(Digest.of("second"), 2, 0, FOREVER)
    service.directory.rotate("robot-0", second, FOREVER)

    def spy(left: bytes, right: bytes) -> bool:
        nonlocal compared
        assert len(left) == len(right) == 32
        compared += 1
        return compare_digest(left, right)

    monkeypatch.setattr(credentials, "compare_digest", spy)
    for name in ("robot-0", "sim", "nobody"):
        compared = 0
        service.connect(name)
        assert compared == 5
    for name in ("g1", "g2", "g3"):
        service.grant(name)
    for name, stored in (("g1", 3), ("g3", 2), ("none", 1)):
        compared = 0
        service.visit(("origin", ORIGIN), ("cookie", f"mikrobi_demo={name}"))
        assert compared == stored


def test_secrets_and_digests_stay_out_of_every_text_form(caplog: pytest.LogCaptureFixture) -> None:
    service = Service()
    secret = f"{SECRET}-robot-0"
    digest = Digest.of(secret)
    credential = Credential(digest, 1, 0, FOREVER)
    session = service.admitted()
    denied = service.connect("wrong")
    enrollment = service.directory.authenticate(digest, service.now)
    assert enrollment
    shown: list[object] = [digest, credential, session, denied, enrollment, service.access]
    texts = [form(value) for value in shown for form in (repr, str, "{!r:}".format)]
    texts += [repr(asdict(credential)), repr(asdict(enrollment)), repr(asdict(session))]
    for value in shown:
        logging.getLogger("synthetic").warning("%s %r", value, value)
    with pytest.raises(ValueError) as error:
        service.directory.rotate("robot-0", Credential(digest, 2, 0, FOREVER), 0)
    texts += [caplog.text, str(error.value), repr(error.value)]
    raw = digest._value
    for text in texts:
        assert SECRET not in text and raw.hex() not in text and repr(raw) not in text
    for value in (digest, credential, enrollment):
        for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
            with pytest.raises(TypeError):
                pickle.dumps(value, protocol)


def test_scope_can_be_stored_and_compared() -> None:
    """What a resume record needs: a plain value without any secret."""
    scope = Scope("p", "d", "h", 3)
    assert pickle.loads(pickle.dumps(scope)) == scope != Scope("p", "d", "h", 4)
    assert len({scope, Scope("p", "d", "h", 3)}) == 1
