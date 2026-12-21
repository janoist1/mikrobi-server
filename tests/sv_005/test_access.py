"""Properties that a random walk does not state clearly: races, isolation, types, bad input."""

import asyncio
import copy
import inspect
from collections.abc import Callable
from dataclasses import FrozenInstanceError, asdict
from hmac import compare_digest
from typing import Any

import pytest
from mypy import api

from mikrobi.identity import admission, credentials, directory, quotas
from mikrobi.identity.admission import (
    STATUS,
    Admission,
    DemoListener,
    Denial,
    DeviceListener,
    Reason,
    hello_board_matches,
)
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Device, Household
from mikrobi.identity.principals import Board, DemoPrincipal, RobotPrincipal, Scope, SimPrincipal
from mikrobi.identity.quotas import BUSY_RETRY_S, Budget, Ledger, Quota, Usage
from tests.sv_005.service import DEMO, FOREVER, HOST, LISTENER, ORIGIN, SECRET, UPGRADE, Service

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
    assert service.access.inspect_usage().device_slots.free == 0


def test_a_late_release_does_not_free_the_slot_of_the_replacement() -> None:
    service = Service(slots=1)
    old, new = service.admitted(), service.admitted()
    assert not service.access.is_current(old) and service.access.is_current(new)
    assert not service.access.release(old)
    assert service.access.inspect_usage().device_slots.free == 0
    assert service.access.release(new) and not service.access.release(new)
    assert service.access.inspect_usage().device_slots.free == 1


def test_a_refused_replacement_leaves_the_old_session_alone() -> None:
    service = Service(device=1)
    old = service.admitted()
    denied = service.connect()
    assert isinstance(denied, Denial) and denied.status == 429
    assert service.access.is_current(old)


# Isolation, types and revocation


def test_a_kept_identity_does_not_follow_a_revocation_or_rebinding() -> None:
    service = Service()
    digest = Digest.of(f"{SECRET}-robot-0")
    kept = service.directory.authenticate(digest)
    assert kept and service.directory.resolve(kept)
    with pytest.raises(FrozenInstanceError):
        kept.scope = None  # type: ignore[misc]
    moved = Device("robot-0", "south", "robot-0", Board.T25S, service.device_quota)
    service.directory.put_device(moved)
    assert service.directory.resolve(kept) is None
    again = service.directory.authenticate(digest)
    assert again and service.directory.resolve(again)
    service.directory.revoke("robot-0")
    assert service.directory.resolve(again) is None
    service.directory.put_device(Device("robot-0", "north", "robot-0", Board.T25S, moved.quota))
    assert service.directory.resolve(kept) is None and service.directory.resolve(again) is None


def test_session_budgets_need_the_exact_current_scope() -> None:
    service = Service(robots=2)
    principal = service.admitted().principal
    assert isinstance(principal, RobotPrincipal)
    own = principal.scope
    assert service.directory.session_budgets(own)
    for fake in (
        Scope(own.principal, own.device, "south", own.epoch),
        Scope(own.principal, "sim", own.household, own.epoch),
        Scope("robot-1", own.device, own.household, own.epoch),
        Scope("nobody", own.device, own.household, own.epoch),
        Scope(own.principal, own.device, own.household, own.epoch + 1),
        Scope(own.principal, own.device, own.household, own.epoch - 1),
    ):
        assert service.directory.session_budgets(fake) is None
    service.directory.revoke("robot-0")
    assert service.directory.session_budgets(own) is None


def test_owner_inspection_returns_copies() -> None:
    service = Service()
    session = service.admitted()
    for usage in (
        service.directory.inspect_device_usage("robot-0"),
        service.directory.inspect_household_usage("north"),
        service.access.inspect_usage().demo,
    ):
        assert isinstance(usage, Usage) and usage.used + usage.reserved + usage.free == usage.limit
        with pytest.raises(FrozenInstanceError):
            usage.used = 0  # type: ignore[misc]
    before = service.directory.inspect_device_usage("robot-0")
    assert service.access.reserve_usage(session, 1)
    assert service.directory.inspect_device_usage("robot-0") != before
    for unknown in (
        service.directory.inspect_device_usage,
        service.directory.inspect_household_usage,
    ):
        with pytest.raises(ValueError) as error:
            unknown("stranger")
        assert "stranger" not in str(error.value)


@pytest.mark.parametrize("bad", ["false", 1, 0, None])
def test_owner_records_are_validated(bad: Any) -> None:
    for quota, enabled in ((Quota(1), bad), (bad, True)):
        with pytest.raises(TypeError):
            Household("north", frozenset(), quota, enabled)
        with pytest.raises(TypeError):
            Device("d", "north", "p", Board.SIM, quota, enabled)
    with pytest.raises(ValueError, match="^unknown board$"):
        Service().directory.enroll("p", bad, Credential(Digest.of("s"), 1, 0, FOREVER))


@pytest.mark.parametrize("bad", [None, "", 1])
def test_a_listener_cannot_match_an_absent_header(bad: Any) -> None:
    for make in (
        lambda: DemoListener(HOST, bad),
        lambda: DemoListener(bad, ORIGIN),
        lambda: DeviceListener(bad, frozenset(Board)),
    ):
        with pytest.raises(TypeError):
            make()


def test_retired_secrets_are_not_scanned_but_stay_unusable(monkeypatch: pytest.MonkeyPatch) -> None:
    service, compared = Service(), 0

    def count(left: bytes, right: bytes) -> bool:
        nonlocal compared
        compared += 1
        return compare_digest(left, right)

    for generation in range(2, 60):
        service.rotate(f"secret-{generation}", generation, overlap=0)
    monkeypatch.setattr(credentials, "compare_digest", count)
    assert service.bearer("secret-59") == 101
    assert compared == 2  # The current credential and the sim's.
    assert service.bearer("secret-58") == 401
    with pytest.raises(ValueError, match="enrolled before"):
        service.rotate("secret-2", 60, overlap=0)


def test_commit_is_true_only_for_the_call_that_charged() -> None:
    service = Service()
    session = service.connect()
    assert isinstance(session, Admission)
    assert service.access.commit(session) and not service.access.commit(session)
    assert service.access.is_current(session)  # Committed before, not fenced.
    assert service.directory.inspect_device_usage("robot-0").used == 1
    fenced = service.connect()
    assert isinstance(fenced, Admission)
    service.directory.revoke("robot-0")
    assert not service.access.commit(fenced) and not service.access.is_current(fenced)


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
    assert "south" not in str(asdict(robot)) and "north" not in str(asdict(sim))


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


@pytest.mark.parametrize(
    "other", [DemoListener("other.test", ORIGIN), DemoListener(HOST, "https://other.test")]
)
def test_a_grant_works_only_on_the_listener_that_issued_it(other: DemoListener) -> None:
    service = Service()
    service.grant("g")
    cookie = "cookie", "mikrobi_demo=g"
    foreign = [("host", other.authority), ("origin", other.origin), *UPGRADE[1:], cookie]
    got = service.access.admit(other, "GET", "/mikrobi/v1/demo/", foreign)
    assert got == Denial(Reason.GRANT) and STATUS[Reason.GRANT] == 401
    # The attempt elsewhere did not spend it.
    assert isinstance(service.visit(("origin", ORIGIN), cookie), Admission)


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


def test_stored_grants_are_bounded_until_they_expire() -> None:
    service = Service()
    for index in range(8):
        assert service.grant(f"g{index}") is None
    assert service.grant("one too many") == Denial(Reason.CAPACITY, BUSY_RETRY_S)
    service.now += 5_000
    assert service.grant("later") is None
