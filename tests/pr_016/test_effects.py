"""E1–E4. Record actual handoffs independently of the durable ledger."""

from collections import Counter
from dataclasses import replace

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.pr_016.models import Key, Ledger, Result, Scope
from tools.schema.validator import canonical

HOME = Scope("h1", "d1", "robot")
OTHERS = [replace(HOME, household="h2"), replace(HOME, device="d2"), replace(HOME, mode="sim")]
KEY = Key(HOME, "a")
BODY = dict(name="volume", args={"level": 1}, ttl_ms=10)
ACCEPTED = Result("accepted", '{"job_id":"j"}')


def test_retry_contract() -> None:
    ledger = Ledger()
    assert ledger.call(HOME, KEY, BODY, 0) == Result("reserved")
    for stage, expected in enumerate([Result("pending"), Result("pending"), ACCEPTED]):
        assert ledger.call(HOME, KEY, dict(reversed(list(BODY.items()))), 1) == expected
        for changes in (dict(name="status"), dict(args={"level": 2}), dict(ttl_ms=11)):
            assert ledger.call(HOME, KEY, BODY | changes, 1) == Result("invalid")
        assert ledger.claim(KEY, 1) is (stage == 0)
        if stage == 1:
            ledger.finish(KEY, ACCEPTED)
            ledger = ledger.restart()


def check_unknown(ledger: Ledger) -> None:
    assert ledger.call(HOME, KEY, BODY, 2) == Result("unknown"), "lost uncertainty"
    assert not ledger.claim(KEY, 2), "redispatched"


def test_unknown_and_mutant() -> None:
    ledger = Ledger()
    ledger.call(HOME, KEY, BODY, 0)
    assert ledger.claim(KEY, 1)
    ledger.finish(KEY, Result("pending"))
    assert ledger.call(HOME, KEY, BODY, 1) == Result("pending")
    ledger.finish(KEY, Result("unknown"))
    ledger.finish(KEY, ACCEPTED)
    check_unknown(ledger)
    recovered = ledger.restart()
    check_unknown(recovered)
    recovered.records.clear()
    with pytest.raises(AssertionError, match="lost uncertainty"):
        check_unknown(recovered)


@pytest.mark.parametrize("stage", ["empty", "reserved", "claimed", "sent", "finished"])
def test_crash_boundary(stage: str) -> None:
    ledger = Ledger()
    if stage != "empty":
        ledger.call(HOME, KEY, BODY, 0)
    if stage in ("claimed", "sent", "finished"):
        assert ledger.claim(KEY, 1)
    # A crash in the gap before the handoff is indistinguishable from lost completion.
    if stage == "finished":
        ledger.finish(KEY, ACCEPTED)
    ledger = ledger.restart()
    if stage in ("sent", "finished"):
        ledger.finish(KEY, Result("ok"))
    expected = {"empty": Result("reserved"), "reserved": Result("failed"), "finished": ACCEPTED}
    assert ledger.call(HOME, KEY, BODY, 2) == expected.get(stage, Result("unknown"))
    assert ledger.claim(KEY, 2) is (stage == "empty")


def test_deadline_and_cancel() -> None:
    ledger = Ledger()
    ledger.call(HOME, KEY, BODY, 0)
    assert ledger.call(HOME, KEY, BODY, 9) == Result("pending")
    assert not ledger.claim(KEY, 10)
    assert ledger.call(HOME, KEY, BODY, 10) == Result("failed")
    for claimed in (True, False):
        ledger = Ledger()
        ledger.call(HOME, KEY, BODY, 0)
        if claimed:
            assert ledger.claim(KEY, 1)
        ledger.interrupt(KEY)
        ledger.finish(KEY, Result("ok"))
        assert ledger.call(HOME, KEY, BODY, 2) == Result("unknown" if claimed else "failed")


def test_effect_scope() -> None:
    ledger = Ledger()
    for actor in [HOME, *OTHERS]:
        key = Key(actor, KEY.id)
        assert ledger.call(actor, key, BODY, 0) == Result("reserved")
        assert ledger.claim(key, 1)
        ledger.finish(key, Result("ok"))
        for foreign in [*OTHERS, HOME]:
            if foreign != actor:
                assert ledger.call(foreign, key, BODY, 2) == Result("denied")
    demo = Scope("h1", "d1", "demo")
    assert ledger.call(demo, Key(demo, "a"), BODY, 0) == Result("denied")


class Effects(RuleBasedStateMachine):
    keys = st.sampled_from([Key(owner, i) for owner in [HOME, *OTHERS] for i in ("a", "b")])

    def __init__(self) -> None:
        super().__init__()
        self.ledger = Ledger()
        self.now = 0
        self.sent: Counter[Key] = Counter()
        self.results: dict[Key, Result] = {}

    @rule(key=keys, changed=st.booleans(), foreign=st.booleans())
    def call(self, key: Key, changed: bool, foreign: bool) -> None:
        actor = replace(key.owner, household="other") if foreign else key.owner
        body = BODY | {"args": {"level": 2}} if changed else BODY
        previous = self.ledger.records.copy()
        result = self.ledger.call(actor, key, body, self.now)
        if foreign:
            assert result == Result("denied") and previous == self.ledger.records
        elif key not in previous:
            assert result == Result("reserved")
        elif previous[key].body != canonical(body):
            assert result == Result("invalid")
        else:
            assert result == (previous[key].result or Result("pending"))

    @rule(key=keys)
    def dispatch(self, key: Key) -> None:
        if self.ledger.claim(key, self.now):
            self.sent[key] += 1
            assert self.sent[key] == 1

    @rule(key=keys, result=st.sampled_from([ACCEPTED, Result("unknown"), Result("failed")]))
    def complete(self, key: Key, result: Result) -> None:
        self.ledger.finish(key, result)

    @rule(key=keys)
    def cancel(self, key: Key) -> None:
        self.ledger.interrupt(key)

    @rule()
    def crash(self) -> None:
        self.ledger = self.ledger.restart()

    @rule(ms=st.integers(1, 15))
    def advance(self, ms: int) -> None:
        self.now += ms
        self.ledger.expire(self.now)

    @invariant()
    def stable_even_after_crash(self) -> None:
        recovered = self.ledger.restart()
        assert self.results.keys() <= recovered.records.keys() == self.ledger.records.keys()
        for key, entry in self.ledger.records.items():
            if entry.result:
                assert self.results.setdefault(key, entry.result) == entry.result
            fallback = Result("unknown" if self.sent[key] else "failed")
            assert recovered.records[key].result == (entry.result or fallback)
            assert not recovered.claim(key, self.now)


TestEffects = Effects.TestCase
TestEffects.settings = settings.get_profile("mikrobi")
