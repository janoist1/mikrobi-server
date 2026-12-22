"""SV-023. Exercise the public boundary with synthetic, deliberately delayed doubles."""

from collections.abc import Callable
from dataclasses import replace
from json import dumps, loads
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal, RobotPrincipal, Scope, SimPrincipal
from mikrobi.tools.registry.registry import Registry
from mikrobi.tools.registry.types import Code, Peer, Result, Status, Ticket, Volume
from mikrobi.tools.registry.wire import encode_call, encode_result
from tools.schema.validator import Schema, parse

BASE = Path("contracts/tools/base")
CASES = loads((BASE / "cases.json").read_bytes())
OWNER = Scope("p1", "d1", "h1", 1)
TOOLS = frozenset({"tools"})
METHODS = frozenset({"status", "volume"})
SIM = SimPrincipal(OWNER, TOOLS)
PEER = Peer(Admission(SIM), "s1", TOOLS, METHODS, METHODS)
ARGS = b'{"level":25}'


class Device:
    def __init__(self) -> None:
        self.now = 0
        self.peer = PEER
        self.sent: list[Ticket] = []
        self.callbacks: list[Callable[[bytes], None]] = []
        self.registry = Registry(
            OWNER, lambda: self.now, self.current, status=self.send, volume=self.send
        )

    def current(self, peer: Peer) -> bool:
        return peer is self.peer

    def send(self, ticket: Ticket, done: Callable[[bytes], None]) -> None:
        self.sent.append(ticket)
        self.callbacks.append(done)

    def reserve(self, *, read: bool = False, target: str | None = None) -> Ticket:
        result = self.registry.reserve(
            self.peer,
            "status" if read else "volume",
            b"{}" if read else ARGS,
            10,
            readback_for=target,
        )
        assert isinstance(result, Ticket)
        return result

    def retry(self, ticket: Ticket) -> Ticket | Result:
        return self.registry.reserve(self.peer, "volume", ARGS, 10, retry_id=ticket.call.id)

    def answer(self, i: int = 0, **changes: object) -> None:
        call = self.sent[i].call
        data = dict(type="result", v=1, sid=call.sid, id=call.id, status="ok")
        self.callbacks[i](dumps(data | changes).encode())


def test_typed_roundtrip() -> None:
    device = Device()
    service = Path("contracts/services")
    assert loads((service / "lock.json").read_bytes()) == {
        k: CASES[k] for k in ("service_revision", "digest", "voice_digest")
    }
    methods = Schema(loads((BASE / "methods.schema.json").read_bytes()))
    voice = Schema(loads(Path("contracts/schema/control.schema.json").read_bytes()))
    catalog = loads((service / "catalog.json").read_bytes())["call"]["registry"]
    assert catalog["status"] == "read" and catalog["volume"] == "mutation"
    for i, vector in enumerate(CASES["positive"]):
        call, answer = vector["call"], vector["result"]
        name = call["name"]
        assert methods.matches(call["args"], name) and methods.matches(answer, name + "Result")
        assert voice.matches(call, "S") and voice.matches(answer, "D")
        ticket = device.registry.reserve(PEER, name, dumps(call["args"]).encode(), call["ttl_ms"])
        assert isinstance(ticket, Ticket)
        assert device.registry.dispatch(ticket)
        assert parse(encode_call(device.sent[i].call)) == call
        device.callbacks[i](dumps(answer).encode())
        outcome = device.registry.poll(PEER, ticket)
        assert parse(encode_result(outcome, PEER.sid, ticket.call.id)) == answer


def test_closed_methods() -> None:
    d = Device()
    empty = Registry(OWNER, lambda: 0, d.current)
    assert empty.reserve(PEER, "volume", ARGS, 10) == Result(Code.DENIED)
    for case in CASES["denied"]:
        result = d.registry.reserve(PEER, case["name"], dumps(case["args"]).encode(), 10)
        assert isinstance(result, Result) and result.status == case["expect"]
    assert d.reserve().call.id == "1"
    assert not d.sent


@pytest.mark.parametrize(
    "token",
    [
        "-0",
        "-1",
        "+1",
        "1.0",
        "1e0",
        "01",
        "true",
        "null",
        '"1"',
        "4294967296",
        "101",
        "NaN",
        "Infinity",
        "{}",
        "[]",
    ],
)
def test_unsigned_digits(token: str) -> None:
    d = Device()
    raw = ('{"level":' + token + "}").encode()
    assert d.registry.reserve(PEER, "volume", raw, 1) == Result(Code.INVALID)
    assert not d.sent


@pytest.mark.parametrize(
    "raw",
    [
        b'{"level":0,"le\\u0076el":1}',
        b"[1]",
        b'{"level":1',
        b'{"level":1}{}',
        b"\xff",
        b" " * 8192 + ARGS,
        b"[" * 2000 + b"]" * 2000,
    ],
    ids=["duplicate", "array", "partial", "two", "encoding", "size", "depth"],
)
def test_bad_proposal(raw: bytes) -> None:
    d = Device()
    assert d.registry.reserve(PEER, "volume", raw, 1) == Result(Code.INVALID)
    assert d.reserve().call.id == "1" and not d.sent


@pytest.mark.parametrize("ttl", [0, -1, True, 30001, 1.0, "10"])
def test_bad_ttl(ttl: Any) -> None:
    d = Device()
    assert d.registry.reserve(PEER, "volume", ARGS, ttl) == Result(Code.INVALID)


@pytest.mark.parametrize(
    "peer",
    [
        replace(PEER, admission=Admission(replace(SIM, scope=replace(OWNER, household="h2")))),
        replace(PEER, admission=Admission(replace(SIM, scope=replace(OWNER, device="d2")))),
        replace(PEER, admission=Admission(replace(SIM, scope=replace(OWNER, epoch=2)))),
        replace(PEER, admission=Admission(DemoPrincipal())),
        replace(PEER, admission=Admission(RobotPrincipal(OWNER, TOOLS))),
        replace(PEER, admission=Admission(replace(SIM, features=frozenset()))),
        replace(PEER, sid=""),
        replace(PEER, negotiated=frozenset()),
        replace(PEER, advertised=frozenset()),
        replace(PEER, allowed=frozenset()),
    ],
    ids=[
        "household",
        "device",
        "epoch",
        "demo",
        "robot",
        "policy",
        "sid",
        "negotiation",
        "removed",
        "acl",
    ],
)
def test_scope_before_lookup(peer: Peer) -> None:
    d = Device()
    t = d.reserve()
    assert d.registry.dispatch(t)
    d.answer()
    d.peer = peer
    assert d.retry(t) == Result(Code.DENIED)
    assert d.registry.reserve(peer, "volume", b"bad", 1) == Result(Code.DENIED)
    assert d.registry.reserve(peer, "volume", ARGS, 1) == Result(Code.DENIED)
    assert d.registry.poll(peer, t) == Result(Code.DENIED)
    assert d.sent == [t]


def test_claim_rechecks_and_is_bound() -> None:
    d = Device()
    t = d.reserve()
    other = Device()
    foreign = other.reserve()
    assert not d.registry.dispatch(foreign)
    assert not d.registry.dispatch(replace(t))
    d.registry.cancel(foreign)
    d.peer = replace(PEER, sid="s2")
    assert not d.registry.dispatch(t)
    assert not d.sent
    assert d.retry(t) == Result(Code.FAILED)
    assert d.registry.reserve(PEER, "volume", ARGS, 1) == Result(Code.DENIED)


def test_one_claim_and_replay() -> None:
    d = Device()
    t = d.reserve()
    for stage in range(3):
        expected = Result(Code.PENDING) if stage < 2 else Result(Code.ACCEPTED, job_id="j")
        assert (
            d.registry.reserve(d.peer, "volume", b'{ "level" : 25 }', 10, retry_id=t.call.id)
            == expected
        )
        for name, args, ttl in [
            ("volume", b'{"level":24}', 10),
            ("volume", ARGS, 11),
            ("status", b"{}", 10),
        ]:
            assert d.registry.reserve(d.peer, name, args, ttl, retry_id=t.call.id) == Result(
                Code.INVALID
            )
        assert d.registry.dispatch(t) is (stage == 0)
        if stage == 1:
            d.answer(status="accepted", data={"job_id": "j"})
            d.answer(status="failed")
            d.peer = replace(PEER, sid="s2")
    assert d.sent == [t]


def test_reads_are_fresh() -> None:
    d = Device()
    for level in range(101):
        t = d.reserve(read=True)
        assert t.call.method == Status()
        assert d.registry.dispatch(t)
        d.answer(-1, data={"level": level})
        assert d.registry.poll(PEER, t) == Result(Code.OK, level=level)
    assert len(d.sent) == 101


def test_cancel_crossing() -> None:
    d = Device()
    t = d.reserve()
    d.registry.cancel(t)
    assert not d.registry.dispatch(t)
    assert d.retry(t) == Result(Code.FAILED)
    claimed = d.reserve()
    assert d.registry.dispatch(claimed)
    d.registry.cancel(claimed)
    d.registry.cancel(t)
    assert d.retry(claimed) == Result(Code.PENDING)
    d.answer()
    assert d.retry(claimed) == Result(Code.OK)
    assert d.registry.poll(PEER, claimed) == Result(Code.DENIED)
    assert d.sent == [claimed]


def test_expiry_and_readback() -> None:
    d = Device()
    waiting = d.reserve()
    sent = d.reserve()
    assert d.registry.dispatch(sent)
    d.now = 9
    assert d.retry(sent) == Result(Code.PENDING)
    assert d.retry(waiting) == Result(Code.PENDING)
    d.now = 10
    d.answer()
    assert not d.registry.dispatch(waiting)
    assert d.retry(waiting) == Result(Code.FAILED)
    assert d.retry(sent) == Result(Code.UNKNOWN)
    key = sent.call.id
    assert d.registry.needs_readback(PEER, key)
    assert not d.registry.needs_readback(replace(PEER), key)
    ordinary = d.reserve(read=True)
    assert d.registry.dispatch(ordinary)
    d.answer(-1, data={"level": 25})
    assert d.registry.needs_readback(PEER, key)
    for failed in [True, False]:
        probe = d.reserve(read=True, target=key)
        assert d.registry.dispatch(probe)
        if failed:
            d.answer(-1, status="failed")
        else:
            d.answer(-1, data={"level": 24})
        assert d.registry.needs_readback(PEER, key) is failed
    assert d.retry(sent) == Result(Code.UNKNOWN)
    assert sum(isinstance(t.call.method, Volume) for t in d.sent) == 1


def test_only_bound_terminal_answers() -> None:
    d = Device()
    t = d.reserve()
    assert d.registry.dispatch(t)
    for bad in [
        dict(status="pending"),
        dict(status="busy"),
        dict(status="invalid"),
        dict(status="denied"),
        dict(status="accepted"),
        dict(data={"level": True}),
        dict(status="accepted", data={"job_id": "?"}),
        dict(sid="s2"),
        dict(id="2"),
        dict(turn=1),
        dict(v=True),
        dict(v=2),
        dict(type="call"),
        dict(data={"action": "x"}),
    ]:
        d.answer(**bad)
        assert d.retry(t) == Result(Code.PENDING)
    d.callbacks[0](b"broken")
    d.callbacks[0](b'{"type":"result","sid":"s1","id":"1","v":1,"status":"ok","data":{"level":-0}}')
    assert d.retry(t) == Result(Code.PENDING)
    d.now = 9
    d.answer(data={})
    assert d.retry(t) == Result(Code.OK, empty_data=True)


def test_restart() -> None:
    for case in CASES["restart"]:
        d = Device()
        d.now = 700000
        t = d.reserve()
        if case["before"] != "reserved":
            assert d.registry.dispatch(t)
        if case["before"] == "accepted":
            d.answer(status="accepted", data={"job_id": "j"})
        d.now = 0
        d.registry.restart()
        d.peer = replace(PEER, sid="s2")
        if d.sent:
            d.answer()
        got = d.retry(t)
        assert isinstance(got, Result) and got.status == case["after"]
        assert d.reserve().call.id != t.call.id
        assert not d.registry.dispatch(t)


def test_bounded_retention() -> None:
    d = Device()
    for i in range(64):
        t = d.reserve()
        assert d.registry.dispatch(t)
        if i:
            d.answer(-1)
    d.now = 899999
    assert d.registry.reserve(PEER, "volume", ARGS, 10) == Result(Code.BUSY)
    d.now += 1
    assert d.reserve().call.id == "65"
    assert d.retry(t) == Result(Code.INVALID)
    d.answer(0)
    assert d.registry.needs_readback(PEER, "1")
    assert d.registry.reserve(PEER, "volume", ARGS, 10, retry_id="1") == Result(Code.UNKNOWN)


def test_redacted_handoff_failure() -> None:
    def broken(ticket: Ticket, done: Callable[[bytes], None]) -> None:
        raise TimeoutError("synthetic")

    d = Device()
    registry = Registry(OWNER, lambda: 0, d.current, volume=broken)
    t = registry.reserve(PEER, "volume", ARGS, 10)
    assert isinstance(t, Ticket) and registry.dispatch(t)
    result = registry.poll(PEER, t)
    assert result == Result(Code.UNKNOWN)
    for item in (t, t.call, t.call.method, PEER, result):
        assert "redacted" in repr(item)


@given(
    st.lists(
        st.sampled_from(["dispatch", "expiry", "answer", "cancel", "retry"]),
        min_size=1,
        max_size=30,
    )
)
def test_interleaving(actions: list[str]) -> None:
    d = Device()
    t = d.reserve()
    terminal = None
    for action in actions:
        if action == "dispatch":
            d.registry.dispatch(t)
        if action == "expiry":
            d.now += 5
            d.registry.expire()
        if action == "answer" and d.sent:
            d.answer()
        if action == "cancel":
            d.registry.cancel(t)
        outcome = d.retry(t)
        assert len(d.sent) <= 1 and isinstance(outcome, Result)
        if terminal is not None:
            assert outcome == terminal
        if outcome.status != Code.PENDING:
            terminal = outcome
        elif d.now >= 10:
            pytest.fail("unsettled at deadline")
