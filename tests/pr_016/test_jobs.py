"""J1–J3. The sender of an ack is the receiver of the durable message."""

from dataclasses import replace

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.pr_016.models import Job, Key, Scope, Update

OWNER = Scope("h1", "d1", "robot")
KEY = Key(OWNER, "j")
ASSIGN = Update(1, "running", 0)
REPORT = Update(1, "uploading", 20)


def check_revision(job: Job, high: int) -> None:
    assert (job.intent.revision if job.intent else -1) == high, "lost assignment"
    if job.checkpoint:
        assert job.checkpoint.revision == high, "stale checkpoint"
    if "S" in job.acks:
        assert job.checkpoint


def test_job_mutant() -> None:
    job = Job(KEY, replace(ASSIGN, revision=2), REPORT)
    with pytest.raises(AssertionError, match="stale checkpoint"):
        check_revision(job, 2)


def test_job_ownership() -> None:
    job = Job(KEY)
    for actor in [
        replace(OWNER, household="x"),
        replace(OWNER, device="x"),
        replace(OWNER, mode="sim"),
    ]:
        for sender in ("S", "D"):
            assert job.receive(actor, "j", sender, ASSIGN) == "denied"
            assert job.ack(actor, "j", sender, 1) == "denied"
    assert job.receive(OWNER, "other", "S", ASSIGN) == "denied"
    assert job.receive(OWNER, "j", "D", REPORT) == "readback"
    assert job.ack(OWNER, "j", "D", 1) == "readback"
    assert job == Job(KEY)


def test_job_restart() -> None:
    job = Job(KEY).restart()
    for sender, update in [("S", ASSIGN), ("D", REPORT)]:
        peer = "D" if sender == "S" else "S"
        assert job.receive(OWNER, "j", sender, update) == "stored"
        job = job.restart()
        before = job.restart()
        assert job.receive(OWNER, "j", sender, update) == "duplicate"
        assert job.receive(OWNER, "j", sender, replace(update, reason="change")) == "readback"
        assert job == before
        assert job.ack(OWNER, "j", peer, 1) == "acked"
        job = job.restart()
        assert job.ack(OWNER, "j", peer, 1) == "duplicate"
    assert job.intent == ASSIGN and job.checkpoint == REPORT
    assert job.receive(OWNER, "j", "D", replace(REPORT, revision=2)) == "readback"
    assert job.receive(OWNER, "j", "S", replace(ASSIGN, revision=2**32 - 1)) == "stored"
    job = job.restart()
    assert not job.acks and job.checkpoint is None
    for sender in ("D", "S"):
        assert job.receive(OWNER, "j", sender, ASSIGN) == "stale"
        assert job.ack(OWNER, "j", sender, 1) == "stale"
    assert job.receive(OWNER, "j", "S", replace(ASSIGN, revision=2**32)) == "invalid"


class Jobs(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.job = Job(KEY)
        self.high = -1

    @rule(
        sender=st.sampled_from(["S", "D"]),
        revision=st.integers(0, 5),
        progress=st.sampled_from([0, 50, 100]),
        foreign=st.booleans(),
        ack=st.booleans(),
    )
    def message(self, sender: str, revision: int, progress: int, foreign: bool, ack: bool) -> None:
        actor = replace(OWNER, device="foreign") if foreign else OWNER
        before = self.job.restart()
        update = Update(revision, "running", progress)
        if ack:
            outcome = self.job.ack(actor, "j", sender, revision)
        else:
            outcome = self.job.receive(actor, "j", sender, update)
        if foreign or revision < self.high:
            assert outcome == ("denied" if foreign else "stale")
        elif revision > self.high:
            if sender == "S" and not ack:
                self.high = revision
                assert outcome == "stored" and self.job.intent == update
            else:
                assert outcome == "readback"
        elif ack:
            if sender == "S" and not before.checkpoint:
                assert outcome == "readback"
            else:
                assert outcome == ("duplicate" if sender in before.acks else "acked")
        else:
            prior = before.intent if sender == "S" else before.checkpoint
            if prior:
                assert outcome == ("duplicate" if prior == update else "readback")
            else:
                assert outcome == "stored" and self.job.checkpoint == update
        if outcome not in ("stored", "acked"):
            assert before == self.job

    @rule()
    def restart(self) -> None:
        self.job = self.job.restart()

    @invariant()
    def durable_high_water(self) -> None:
        assert self.job.restart() == self.job
        check_revision(self.job, self.high)


TestJobs = Jobs.TestCase
TestJobs.settings = settings.get_profile("mikrobi")
