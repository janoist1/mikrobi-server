"""Bounds, job revisions and redaction of what a reconnect may restore."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path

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
from tests.pr_016.jobs import Job, Update
from tests.pr_016.models import Key
from tests.pr_016.models import Scope as Owner
from tests.sv_022.rig import Rig, hello, text, turns

SCOPE = Scope("p", "d", "h", 1)
OWNER = Owner("h", "d", "robot")
KEY = Key(OWNER, "j")


def record(principal: str = "p", ended: int = 0) -> Record:
    return Record(Scope(principal, "d", "h", 1), 1, ended, ended, (), ((1, text(1)),), {})


def test_context_is_the_latest_gapless_run() -> None:
    entries = [text(n) for n in range(1, MAX_TURNS + 3)]
    assert turns(newest(entries)) == list(range(3, MAX_TURNS + 3))
    half = Exchange("é" * (MAX_BYTES // 4), "")  # Counted in bytes, not characters.
    assert newest([half, half]) == (half, half)
    assert newest([half, text(1), half]) == (text(1), half)
    assert newest([text(1), Exchange("", "x" * (MAX_BYTES + 1)), text(2)]) == (text(2),)
    assert newest([text(1), None, text(3)]) == (text(3),)
    assert newest([text(1), None]) == newest([]) == ()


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
    assert store.find(SCOPE, offer, WINDOW_US) == ((text(1),), 0)
    parts[field] = 2 if field == "epoch" else "x"
    assert store.find(Scope(**parts), offer, 0) is None  # type: ignore[arg-type]
    assert store.find(SCOPE, offer, WINDOW_US + 1) is None
    for forged in (-1, 2, True):
        assert store.find(SCOPE, Resume("s", forged, ()), 0) is None


def test_job_revisions() -> None:
    durable = {"behind": 5, "same": 4, "ahead": 3, "unseen": 0}
    acknowledged = {"behind": 4, "same": 4, "ahead": 4, "foreign": 9}
    expected = JobPlan((("behind", 5), ("same", 4), ("unseen", 0)), ("ahead",))
    assert plan_jobs(durable, acknowledged) == expected
    assert durable["ahead"] == 3


def restarts() -> Iterator[tuple[str, dict[str, int], dict[str, int], set[str]]]:
    """Case, S's published revision, the one D acknowledged and the jobs that S resends.

    As the README of the vectors says, `queue` is output of S and `job` is receipt by D. A
    higher revision retires an older report on both.
    """
    for case in json.loads(Path("contracts/services/vectors/jobs.json").read_bytes())["cases"]:
        published: dict[str, int] = {}
        acknowledged: dict[str, int] = {}
        for step in case["steps"]:
            if step["action"] == "restart":
                resend = {"j"} if "S" in step.get("resend", {}) else set[str]()
                yield case["id"], dict(published), dict(acknowledged), resend
            if step.get("sender") != "S" or step["action"] not in ("queue", "job"):
                continue
            revision = step["message"]["revision"]
            if step["action"] == "queue" and step["expect"] in ("sent", "waiting"):
                published["j"] = revision
            elif step["action"] == "job" and step["ack"]:
                acknowledged["j"] = revision
                if published.get("j", revision) < revision:
                    del published["j"]


def test_frozen_restarts_decide_what_is_resent() -> None:
    cases = list(restarts())
    for name, published, acknowledged, resend in cases:
        plan = plan_jobs(published, acknowledged)
        assert set(dict(plan.deliver)) == resend and not plan.readback, name
    # The decisive one: S resends the revision that D has already acknowledged.
    assert ("conflicting-intent", {"j": 2}, {"j": 2}, {"j"}) in cases and len(cases) == 5


def test_an_unnoticed_conflict_is_reconciled_after_a_reconnect() -> None:
    """The PR-016 model at both ends. The socket is lost before the J2 deadline of S."""
    server, device = Job(KEY), Job(KEY)
    queued, running = Update(1, "queued", 0), Update(1, "running", 0)
    assert device.receive(OWNER, "j", "S", queued).ack
    assert server.queue("S", running) == "sent"
    assert not device.receive(OWNER, "j", "S", running).ack
    server, device = server.restart(), device.restart()
    assert device.intent == queued and server.outbox.reconnect("s2") == {"S": 0}
    # The device offers revision 1. Only a resend makes S notice the different content.
    assert plan_jobs({"j": 1}, {"j": queued.revision}).deliver == (("j", 1),)
    assert not device.receive(OWNER, "j", "S", running).ack
    assert server.advance(5000, 5000) == "readback"


class Store:
    """Durable revisions of two scopes. Any other access is an error."""

    def __init__(self) -> None:
        self.by_principal = {"robot-a": {"bag": 7, "photo": 2, "held": 4}, "robot-b": {"bag": 1}}

    def revisions(self, scope: Scope) -> dict[str, int]:
        return self.by_principal[scope.principal]


@pytest.mark.asyncio
async def test_jobs_follow_the_scope_and_survive_a_restart() -> None:
    rig, store = Rig(), Store()
    async with rig.session() as old:
        await old.turn(1)
        assert old.owner.jobs(store).deliver == (("bag", 7), ("photo", 2), ("held", 4))
    offer = (("bag", 6), ("photo", 3), ("ghost", 1), ("held", 4))
    async with rig.session(hello("s1", 1, offer)) as new:
        assert old.owner.jobs(store) == JobPlan((), ())
        assert new.owner.jobs(store) == JobPlan((("bag", 7), ("held", 4)), ("photo",))
        async with rig.session(hello("s1", 1, offer), "robot-b") as foreign:
            assert foreign.owner.jobs(store) == JobPlan((("bag", 1),), ())
    rig.restart()
    async with rig.session(hello("s1", 1, offer)) as after:
        # Expired: the forged revisions of the offer count for nothing.
        assert after.owner.jobs(store) == JobPlan((("bag", 7), ("photo", 2), ("held", 4)), ())


def test_no_text_form_shows_content(caplog: pytest.LogCaptureFixture) -> None:
    secret = Exchange("private words", "secret answer")
    stored = Record(Scope("who", "what", "where", 1), 1, 5, 5, (secret,), ((1, secret),), {})
    plan = JobPlan((("who", 1),), ("what",))
    with caplog.at_level(logging.INFO):
        for value in (secret, stored, plan):
            logging.info("%s %r", value, value)
            assert f"{value}{value!r}" == f"{type(value).__name__}(redacted)" * 2
    assert not any(word in caplog.text for word in ("private", "secret", "who", "what"))
