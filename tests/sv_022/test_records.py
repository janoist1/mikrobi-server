"""Bounds, job revisions and redaction of what a reconnect may restore."""

import logging

import pytest

from mikrobi.adapters.v1.hello.negotiation import Resume
from mikrobi.identity.principals import Scope
from mikrobi.sessions.resume.records import (
    MAX_BYTES,
    MAX_RECORDS,
    MAX_TURNS,
    WINDOW_US,
    Exchange,
    JobPlan,
    Record,
    Records,
    newest,
    plan_jobs,
)
from tests.sv_022.rig import Rig, hello, text, turns

SCOPE = Scope("p", "d", "h", 1)


def record(principal: str = "p", ended: int = 0) -> Record:
    return Record(Scope(principal, "d", "h", 1), 1, ended, (), ((1, text(1)),))


def test_context_is_the_latest_gapless_run() -> None:
    entries = [text(n) for n in range(1, MAX_TURNS + 3)]
    assert turns(newest(entries)) == list(range(3, MAX_TURNS + 3))
    half = Exchange("é" * (MAX_BYTES // 4), "")  # Counted in bytes, not characters.
    assert newest([half, half]) == (half, half)
    assert newest([half, text(1), half]) == (text(1), half)
    assert newest([text(1), Exchange("", "x" * (MAX_BYTES + 1)), text(2)]) == (text(2),)
    assert newest([]) == ()


def test_records_are_bounded_per_principal() -> None:
    store = Records()
    store.add("other", record("q"))
    for n in range(MAX_RECORDS):
        store.add(f"s{n}", record())
    assert len(store) == MAX_RECORDS + 1 and "s0" in store
    store.add("last", record())
    assert len(store) == MAX_RECORDS + 1
    assert "s0" not in store and "s1" in store and "last" in store and "other" in store


@pytest.mark.parametrize("field", ["principal", "device", "household", "epoch"])
def test_every_part_of_the_scope_counts(field: str) -> None:
    store = Records()
    store.add("s", record())
    parts: dict[str, object] = dict(principal="p", device="d", household="h", epoch=1)
    offer = Resume("s", 1, ())
    assert store.find(SCOPE, offer, WINDOW_US) == (text(1),)
    parts[field] = 2 if field == "epoch" else "x"
    assert store.find(Scope(**parts), offer, 0) is None  # type: ignore[arg-type]
    assert store.find(SCOPE, offer, WINDOW_US + 1) is None
    for forged in (-1, 2, True):
        assert store.find(SCOPE, Resume("s", forged, ()), 0) is None


def test_job_revisions() -> None:
    durable = {"behind": 5, "same": 4, "ahead": 3, "unseen": 0}
    acknowledged = {"behind": 4, "same": 4, "ahead": 4, "foreign": 9}
    assert plan_jobs(durable, acknowledged) == JobPlan((("behind", 5), ("unseen", 0)), ("ahead",))
    assert durable["ahead"] == 3


class Store:
    """Durable revisions of two scopes. Any other access is an error."""

    def __init__(self) -> None:
        self.by_principal = {"robot-a": {"bag": 7, "photo": 2}, "robot-b": {"bag": 1}}

    def revisions(self, scope: Scope) -> dict[str, int]:
        return self.by_principal[scope.principal]


@pytest.mark.asyncio
async def test_jobs_follow_the_scope_and_survive_a_restart() -> None:
    rig, store = Rig(), Store()
    async with rig.session() as old:
        await old.turn(1)
        assert old.owner.jobs(store).deliver == (("bag", 7), ("photo", 2))
    offer = (("bag", 6), ("photo", 3), ("ghost", 1))
    async with rig.session(hello("s1", 1, offer)) as new:
        assert old.owner.jobs(store) == JobPlan((), ())
        assert new.owner.jobs(store) == JobPlan((("bag", 7),), ("photo",))
        async with rig.session(hello("s1", 1, offer), "robot-b") as foreign:
            assert foreign.owner.jobs(store) == JobPlan((("bag", 1),), ())
    rig.restart()
    async with rig.session(hello("s1", 1, offer)) as after:
        # Expired: the forged revisions of the offer count for nothing.
        assert after.owner.jobs(store) == JobPlan((("bag", 7), ("photo", 2)), ())


def test_no_text_form_shows_content(caplog: pytest.LogCaptureFixture) -> None:
    secret = Exchange("private words", "secret answer")
    stored = Record(Scope("who", "what", "where", 1), 1, 5, (secret,), ((1, secret),))
    plan = JobPlan((("who", 1),), ("what",))
    with caplog.at_level(logging.INFO):
        for value in (secret, stored, plan):
            logging.info("%s %r", value, value)
            assert f"{value}{value!r}" == f"{type(value).__name__}(redacted)" * 2
    assert not any(word in caplog.text for word in ("private", "secret", "who", "what"))
