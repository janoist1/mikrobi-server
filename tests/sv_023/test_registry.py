"""Scope, single dispatch, deadline and readback rules, one at a time."""

from dataclasses import replace
from typing import Any

import pytest

from mikrobi.identity.directory import Household
from mikrobi.identity.principals import Board, DemoPrincipal, RobotPrincipal
from mikrobi.tools.registry.methods import STATUS, VOLUME
from mikrobi.tools.registry.registry import MAX_TTL_MS, READ_KEEP_MS, RETENTION_MS, Registry
from mikrobi.tools.registry.types import Code, Peer, Result, Ticket
from tests.sv_005.service import Service
from tests.sv_023.test_wire import CASES
from tests.sv_023.world import ARGS, METHODS, OWNER, TOOLS, TTL, World, peer

DENIED = Result(Code.DENIED)
INVALID = Result(Code.INVALID)
BUSY = Result(Code.BUSY)

FOREIGN = {
    "household": peer(replace(OWNER, household="h2")),
    "device": peer(replace(OWNER, device="d2")),
}
REFUSED = {
    "robot": peer(kind=RobotPrincipal),
    "demo": peer(kind=DemoPrincipal),
    "no-household": peer(replace(OWNER, household="")),
    "no-device": peer(replace(OWNER, device="")),
    "policy": peer(features=frozenset()),
    "negotiation": peer(negotiated=frozenset()),
    "advertised": peer(advertised=frozenset({"status"})),
    "allowed": peer(allowed=frozenset({"status"})),
    "no-readback": peer(advertised=frozenset({"volume"})),
    "sid": peer(sid=""),
}


@pytest.mark.parametrize("other", FOREIGN.values(), ids=FOREIGN)
def test_other_scope_sees_and_changes_nothing(other: Peer) -> None:
    world = World()
    world.online.add(other.admission)
    waiting = world.reserve()
    assert not world.registry.dispatch(other, waiting)
    world.registry.cancel(other, waiting)
    assert world.status(waiting) is Code.PENDING
    assert world.registry.dispatch(world.home, waiting)
    assert not world.answer(waiting, by=other)
    assert world.status(waiting) is Code.PENDING
    assert world.registry.poll(other, waiting) == DENIED
    assert world.retry(waiting, by=other) == INVALID
    world.now = TTL + 1
    assert world.registry.unresolved(world.home) == {waiting: "status"}
    assert world.registry.unresolved(other) == {}
    assert world.try_reserve("status", by=other, readback_for=waiting) == INVALID
    # The uncertain effect of one device does not hold up another.
    own = world.start(by=other)
    assert own != waiting
    assert world.answer(own, by=other)
    assert world.registry.unresolved(world.home) == {waiting: "status"}
    assert [to for to, _ in world.sent] == [world.home, other]


@pytest.mark.parametrize("other", REFUSED.values(), ids=REFUSED)
def test_default_deny_before_validation_and_lookup(other: Peer) -> None:
    world = World()
    identifier = world.start()
    world.online.add(other.admission)
    for args in (ARGS, "broken"):
        assert world.try_reserve(args=args, by=other) == DENIED
        assert world.retry(identifier, args=args, by=other) == DENIED
    assert world.registry.poll(other, identifier) == DENIED
    assert not world.registry.dispatch(other, identifier)
    assert not world.answer(identifier, by=other)
    world.registry.cancel(other, identifier)
    assert len(world.sent) == 1 and world.status(identifier) is Code.PENDING


def test_connection_that_is_not_current() -> None:
    world = World()
    old = world.home
    waiting = world.reserve()
    world.reconnect(peer(sid="s2"))
    assert world.try_reserve(by=old) == DENIED
    assert world.registry.poll(old, waiting) == DENIED
    assert world.registry.unresolved(old) == {}
    assert not world.registry.dispatch(world.home, waiting)
    assert not world.registry.dispatch(old, waiting)
    assert world.status(waiting) is Code.FAILED and not world.sent


def test_answer_belongs_to_the_connection_that_asked() -> None:
    world = World()
    old = world.home
    identifier = world.start()
    world.reconnect(peer(sid="s1"))
    assert not world.answer(identifier, by=old) and not world.answer(identifier)
    assert world.status(identifier) is Code.PENDING
    world.now = TTL + 1
    assert world.status(identifier) is Code.UNKNOWN


def test_revoked_epoch_gets_no_outcome_but_keeps_the_uncertainty() -> None:
    world = World()
    done = world.start()
    assert world.answer(done)
    lost = world.start()
    world.now = TTL + 1
    world.reconnect(peer(replace(OWNER, epoch=2), "s2"))
    assert world.retry(done) == world.retry(lost) == INVALID
    assert world.try_reserve() == BUSY
    assert world.registry.unresolved(world.home) == {lost: "status"}


def test_policy_and_capability_are_checked_again_at_claim() -> None:
    nothing: frozenset[str] = frozenset()
    for change in ("allowed", "advertised", "negotiated"):
        world = World()
        identifier = world.reserve()
        fields = dict.fromkeys(("negotiated", "advertised", "allowed")) | {change: nothing}
        kept = {k: getattr(world.home, k) if v is None else v for k, v in fields.items()}
        reduced = Peer(world.home.admission, world.home.sid, **kept)
        assert not world.registry.dispatch(reduced, identifier)
        assert world.status(identifier) is Code.FAILED
        assert not world.registry.dispatch(world.home, identifier) and not world.sent


def test_fenced_intent_is_withdrawn() -> None:
    world = World()
    first = world.reserve()
    world.live = False
    assert not world.registry.dispatch(world.home, first)
    assert world.status(first) is Code.FAILED
    world.live = True
    assert not world.registry.dispatch(world.home, first)
    # An abandoned reservation does not hold up the next turn.
    turns = {1: True, 2: True}
    world.reserve(live=lambda: turns[1])
    assert world.try_reserve() == BUSY
    turns[1] = False
    second = world.start(live=lambda: turns[2])
    turns[2] = False
    # The claim survives the fence, but its outcome no longer reaches the turn.
    assert world.status(second) is Code.PENDING
    assert world.answer(second)
    assert world.registry.poll(world.home, second) == DENIED
    assert world.status(second) is Code.OK
    assert len(world.sent) == 1


def test_duplicate_runs_once_and_returns_the_outcome() -> None:
    world = World()
    identifier = world.reserve()
    accepted = Result(Code.ACCEPTED, '{"job_id":"j"}')
    for stage, expected in enumerate([Result(Code.PENDING), Result(Code.PENDING), accepted]):
        assert world.retry(identifier, args=' { "level" : 25 } ') == expected
        for changed in (dict(args='{"level":24}'), dict(ttl_ms=11), dict(name="status", args="{}")):
            assert world.retry(identifier, **changed) == INVALID
        assert world.registry.dispatch(world.home, identifier) is (stage == 0)
        if stage == 1:
            assert world.answer(identifier, status="accepted", data={"job_id": "j"})
            assert not world.answer(identifier, status="failed")
            world.reconnect(peer(sid="s2"))
    assert len(world.sent) == 1


def test_one_open_mutation_per_method() -> None:
    world = World()
    first = world.reserve()
    assert world.try_reserve() == BUSY
    assert world.registry.dispatch(world.home, first)
    assert world.try_reserve(args='{"level":26}') == BUSY
    world.reserve("status")
    assert world.answer(first)
    assert isinstance(world.try_reserve(), Ticket)


def test_retry_never_reserves() -> None:
    world = World()
    read = world.reserve("status")
    assert world.retry("r-9") == INVALID
    assert world.retry(read, name="status", args="{}") == INVALID
    assert not world.sent


def test_reads_run_anew_and_are_given_out_once() -> None:
    world = World()
    for level in range(100):
        identifier = world.start("status")
        assert world.registry.poll(world.home, identifier) == Result(Code.PENDING)
        assert world.answer(identifier, data={"level": level})
        got = world.registry.poll(world.home, identifier)
        assert got == Result(Code.OK, f'{{"level":{level}}}')
        assert world.registry.poll(world.home, identifier) == DENIED
    assert len(world.sent) == 100


def test_read_outcome_survives_a_late_poll() -> None:
    world = World()
    identifier = world.start("status")
    world.now = TTL - 1
    assert world.answer(identifier, data={"level": 1})
    lost = world.start("status", ttl=1)
    world.now += READ_KEEP_MS - 1
    assert world.registry.poll(world.home, identifier).status is Code.OK
    assert world.registry.poll(world.home, lost).status is Code.FAILED
    unread = world.start("status", ttl=1)
    assert world.answer(unread, data={"level": 1})
    world.now += READ_KEEP_MS
    assert world.registry.poll(world.home, unread) == DENIED


def test_cancel_before_and_after_the_claim() -> None:
    world = World()
    waiting = world.reserve()
    world.registry.cancel(world.home, waiting)
    assert not world.registry.dispatch(world.home, waiting)
    assert world.status(waiting) is Code.FAILED
    claimed = world.start()
    world.registry.cancel(world.home, claimed)
    assert world.status(claimed) is Code.PENDING
    assert world.answer(claimed)
    world.registry.cancel(world.home, claimed)
    assert world.status(claimed) is Code.OK


def test_deadline_boundary() -> None:
    for late in (0, 1):
        world = World()
        waiting = world.reserve()
        world.now = TTL - 1 + late
        assert world.status(waiting) is (Code.FAILED if late else Code.PENDING)
        assert world.registry.dispatch(world.home, waiting) is not bool(late)
        assert world.status(waiting) is (Code.FAILED if late else Code.PENDING)
        world = World()
        sent = world.start()
        world.now = TTL + late  # The device got TTL whole milliseconds.
        assert world.answer(sent) is not bool(late)
        assert world.status(sent) is (Code.UNKNOWN if late else Code.OK)


@pytest.mark.parametrize("ttl", [1, TTL, MAX_TTL_MS])
@pytest.mark.parametrize("up", [0, 999], ids=["clock-rounds-down", "clock-rounds-up"])
def test_the_device_gets_the_whole_window_that_was_sent(ttl: int, up: int) -> None:
    """The clock shows whole milliseconds. The call goes out at any point between two of them."""
    for sent_us in range(5000, 6000, 100):
        for late_us, counts in ((-1, True), (2000, False)):
            world = World()
            world.now = (sent_us + up) // 1000
            identifier = world.start(ttl=ttl)
            window = world.sent[0][1]["ttl_ms"]
            assert window == ttl <= MAX_TTL_MS
            world.now = (sent_us + 1000 * window + late_us + up) // 1000
            assert world.answer(identifier) is counts, (sent_us, late_us)


def test_device_gets_the_remaining_ttl() -> None:
    world = World()
    identifier = world.reserve(ttl=30_000)
    world.now = 29_000
    assert world.registry.dispatch(world.home, identifier)
    assert world.sent[0][1]["ttl_ms"] == 1000
    assert world.retry(identifier, ttl_ms=30_000).status is Code.PENDING


def test_time_that_passes_during_the_checks_counts() -> None:
    world = World()

    def slow() -> bool:
        world.now += TTL // 2
        return True

    identifier = world.reserve(live=slow)
    assert not world.registry.dispatch(world.home, identifier)
    assert not world.sent


def test_unknown_needs_its_own_readback() -> None:
    world = World()
    identifier = world.start()
    world.now = TTL + 1
    assert not world.answer(identifier)
    assert world.status(identifier) is Code.UNKNOWN
    assert world.try_reserve() == BUSY
    ordinary = world.start("status")
    assert world.answer(ordinary, data={"level": 25})
    assert world.registry.unresolved(world.home) == {identifier: "status"}
    world.reconnect(peer(sid="s2"))
    for data in (dict(status="failed"), dict(status="ok", data={"level": 24})):
        assert world.registry.unresolved(world.home) == {identifier: "status"}
        assert world.try_reserve() == BUSY
        probe = world.start("status", readback_for=identifier)
        assert world.answer(probe, **data)
    assert world.registry.unresolved(world.home) == {}
    assert world.try_reserve("status", readback_for=identifier) == INVALID
    assert world.status(identifier) is Code.UNKNOWN
    assert not world.answer(identifier)
    assert isinstance(world.try_reserve(), Ticket)
    assert [call["name"] for _, call in world.sent].count("volume") == 1


def test_readback_target_must_be_uncertain() -> None:
    world = World()
    identifier = world.start()
    assert world.try_reserve("status", readback_for=identifier) == INVALID
    assert world.answer(identifier, status="unknown")
    assert world.try_reserve("volume", readback_for=identifier) == INVALID
    assert world.try_reserve("status", readback_for="r-9") == INVALID
    probe = world.start("status", readback_for=identifier)
    world.now = TTL + 1
    assert not world.answer(probe, data={"level": 1})
    assert world.registry.unresolved(world.home) == {identifier: "status"}


def test_handoff_outcomes() -> None:
    def broken() -> bool:
        raise RuntimeError("synthetic")

    def answered(taken: bool) -> bool:
        assert world.answer(world.sent[-1][1]["id"])
        assert not world.registry.dispatch(world.home, world.sent[-1][1]["id"])
        return taken

    for on_send, handed, expected in (
        (lambda: False, False, Code.FAILED),
        (broken, True, Code.UNKNOWN),
        (lambda: answered(True), True, Code.OK),
        (lambda: answered(False), False, Code.OK),
    ):
        world = World()
        world.on_send = on_send
        identifier = world.reserve()
        assert world.registry.dispatch(world.home, identifier) is handed
        assert not world.registry.dispatch(world.home, identifier)
        assert world.status(identifier) is expected and len(world.sent) == 1


@pytest.mark.parametrize("case", CASES["restart"], ids=lambda case: case["before"])
def test_restart_cases(case: dict[str, str]) -> None:
    world = World()
    world.now = 700_000
    identifier = world.reserve()
    if case["before"] != "reserved":
        assert world.registry.dispatch(world.home, identifier)
    if case["before"] == "accepted":
        assert world.answer(identifier, status="accepted", data={"job_id": "j"})
    read = world.start("status")
    old, world.now = world.home, 0
    world.registry.restart("r2")
    assert not world.answer(identifier)
    assert world.registry.poll(old, read) == DENIED
    world.reconnect(peer(sid="s2"))
    assert world.status(identifier).value == case["after"]
    assert not world.registry.dispatch(world.home, identifier)
    uncertain = case["after"] == "unknown"
    assert world.registry.unresolved(world.home) == ({identifier: "status"} if uncertain else {})
    world.now = RETENTION_MS - 1
    assert world.status(identifier).value == case["after"]
    assert world.reserve("status").startswith("r2-")
    world.now += 1
    assert world.status(identifier) is (Code.UNKNOWN if uncertain else Code.INVALID)


def test_ledger_is_bounded_and_keeps_open_and_uncertain_records() -> None:
    world = World()
    for _ in range(63):
        assert world.answer(world.start())
    lost = world.start()
    world.now = TTL + 1
    assert world.registry.unresolved(world.home) == {lost: "status"}
    assert world.answer(world.start("status", readback_for=lost), data={"level": 1})
    assert world.try_reserve() == BUSY
    assert world.status("r-1") is Code.OK
    world.now = RETENTION_MS - 1
    assert world.try_reserve() == BUSY
    world.now += 1
    held = world.start()
    assert world.status("r-1") is Code.INVALID and world.status(lost) is Code.UNKNOWN
    world.now += 10 * RETENTION_MS
    world.registry.expire()
    world.now += 10 * RETENTION_MS
    assert world.status(held) is Code.UNKNOWN and world.try_reserve() == BUSY


def test_reads_are_bounded_apart_from_mutations() -> None:
    world = World()
    for _ in range(64):
        world.reserve("status")
    assert world.try_reserve("status") == BUSY
    assert isinstance(world.try_reserve(), Ticket)


def test_idle_devices_free_their_memory() -> None:
    world = World()
    assert world.answer(world.start())
    world.now = RETENTION_MS
    world.registry.expire()
    assert not vars(world.registry)["_ledgers"]


@pytest.mark.parametrize("run", ["", "a b", "x" * 33])
def test_run_is_a_short_identifier(run: str) -> None:
    options: dict[str, Any] = dict(send=lambda to, call: True, now_ms=lambda: 0)
    with pytest.raises(ValueError, match="run"):
        Registry(Board.SIM, run, [STATUS, VOLUME], current=lambda admission: True, **options)


def test_records_do_not_print_their_content() -> None:
    world = World()
    identifier = world.start("status")
    assert world.answer(identifier, data={"level": 42})
    result = world.registry.poll(world.home, identifier)
    for record in (world.home, result):
        assert repr(record) == f"{type(record).__name__}(redacted)"


def test_with_the_real_access_control() -> None:
    service = Service()
    service.directory.put_household(Household("south", TOOLS, service.home))
    sent: list[str] = []

    def send(to: Peer, call: str) -> bool:
        sent.append(call)
        return True

    registry = Registry(
        Board.SIM,
        "r",
        [STATUS, VOLUME],
        send=send,
        current=service.access.is_current,
        now_ms=lambda: service.now,
    )

    def connect() -> Peer:
        return Peer(service.admitted("sim"), "s1", TOOLS, METHODS, METHODS)

    first = connect()
    ticket = registry.reserve(first, "volume", ARGS, TTL, lambda: True)
    assert isinstance(ticket, Ticket)
    second = connect()
    assert not registry.dispatch(first, ticket.id) and not registry.dispatch(second, ticket.id)
    assert registry.retry(second, ticket.id, "volume", ARGS, TTL) == Result(Code.FAILED)
    ticket = registry.reserve(second, "volume", ARGS, TTL, lambda: True)
    assert isinstance(ticket, Ticket)
    service.directory.revoke("sim")
    assert not registry.dispatch(second, ticket.id) and not sent
