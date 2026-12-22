"""J1–J3. Receiver decisions and sender flights are separate observations."""

from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from contracts.services.check import read
from tests.pr_016.jobs import Job, Outbox, Update
from tests.pr_016.models import Key, Scope
from tools.schema.validator import Object

OWNER = Scope("h1", "d1", "robot")
KEY = Key(OWNER, "j")
ASSIGN = Update(1, "queued", 0)
REPORT = Update(1, "uploading", 20)
ACK_MS = read(Path("contracts/services/catalog.json"))["job"]["timeout_ms"]


def check_revision(job: Job, high: int) -> None:
    assert (job.intent.revision if job.intent else -1) == high, "lost assignment"
    if job.checkpoint:
        assert job.checkpoint.revision == high, "stale checkpoint"


def test_job_mutant() -> None:
    class KeepCheckpoint(Job):
        def assign(self, update: Update) -> None:
            self.intent = update

    job = KeepCheckpoint(KEY)
    job.receive(OWNER, "j", "S", ASSIGN)
    job.receive(OWNER, "j", "D", REPORT)
    job.receive(OWNER, "j", "S", replace(ASSIGN, revision=2))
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
            assert job.receive(actor, "j", sender, ASSIGN).outcome == "denied"
            assert Outbox(KEY).ack(actor, "j", sender, 1, "s1") == "denied"
    assert job.receive(OWNER, "other", "S", ASSIGN).outcome == "denied"
    assert job.receive(OWNER, "j", "S", replace(ASSIGN, revision=2**32)).outcome == "invalid"
    assert job == Job(KEY)


def update(msg: Object) -> Update:
    return Update(msg["revision"], msg["state"], msg["progress"], msg.get("reason"))


@pytest.mark.parametrize(
    "case", read(Path("contracts/services/vectors/jobs.json"))["cases"], ids=lambda c: c["id"]
)
def test_job_vectors(case: Object) -> None:
    key = Key(Scope(**case["owner"]), "j")
    job = Job(key)
    socket = 1
    for step in case["steps"]:
        if step["action"] == "restart":
            job = job.restart()
            socket += 1
            assert job.outbox.reconnect(f"s{socket}") == step.get("resend", {})
            assert step["expect"] == "restarted"
            continue
        if step["action"] == "advance":
            assert job.advance(step["ms"], ACK_MS) == step["expect"]
            continue
        actor = Scope(**step["actor"])
        msg = step["message"]
        sender = step.get("sender", "S")
        match step["action"]:
            case "job":
                reply = job.receive(actor, msg["id"], sender, update(msg))
                outcome = reply.outcome
                assert reply.ack is step["ack"]
            case "resolve":
                outcome = job.resolve(
                    actor,
                    msg["name"],
                    msg["args"]["id"],
                    step.get("device_revision"),
                    step.get("device_content"),
                )
                if outcome == "acked":
                    assert not job.conflict and job.next_revision is None
                    assert "S" not in job.outbox.outstanding
            case "queue":
                outcome = job.queue(sender, update(msg))
            case "job_ack":
                outcome = job.outbox.ack(actor, msg["id"], sender, msg["revision"], msg["sid"])
                if "progress" in step:
                    assert outcome == "sent" and "D" in job.outbox.outstanding
                    assert job.outbox.outstanding["D"].progress == step["progress"]
            case _:
                pytest.fail("unknown job event")
        assert outcome == step["expect"]


def test_job_restart() -> None:
    job = Job(KEY)
    for sender, update in [("S", ASSIGN), ("D", REPORT)]:
        assert job.receive(OWNER, "j", sender, update).ack
        job = job.restart()
        duplicate = job.receive(OWNER, "j", sender, update)
        assert duplicate.ack and duplicate.outcome == "duplicate"
    assert job.intent == ASSIGN and job.checkpoint == REPORT
    assert job.resolve(OWNER, "job.status", "j", 1) == "ignored"
    assert not job.receive(OWNER, "j", "D", replace(REPORT, revision=2)).ack
    assert job.restart().resolve(OWNER, "job.status", "j", 2) == "revision+1"
    assert not job.receive(OWNER, "j", "S", replace(ASSIGN, revision=3)).ack
    assert job.resolve(OWNER, "job.status", "j", 2) == "revision+1"
    assert not job.receive(OWNER, "j", "S", replace(ASSIGN, revision=2)).ack
    assert job.receive(OWNER, "j", "S", replace(ASSIGN, revision=3)).ack
    assert job.restart().checkpoint is None


def test_silent_device_ahead() -> None:
    server, device = Job(KEY), Job(KEY)
    restored = replace(ASSIGN, revision=3)
    assert device.receive(OWNER, "j", "S", replace(ASSIGN, revision=5)).ack
    assert server.queue("S", restored) == "sent"
    assert not device.receive(OWNER, "j", "S", restored).ack
    assert server.advance(5000, ACK_MS) == "readback"
    assert server.queue("S", replace(ASSIGN, revision=4)) == "conflict"
    assert device.intent
    assert server.resolve(OWNER, "job.status", "j", device.intent.revision) == "revision+1"
    recovered = replace(ASSIGN, revision=6)
    assert server.queue("S", recovered) == "sent"
    assert device.receive(OWNER, "j", "S", recovered).ack
    assert server.outbox.ack(OWNER, "j", "D", 6, "s1") == "acked"
    cancel = Update(7, "cancelled", 0)
    assert server.queue("S", cancel) == "sent"
    assert device.receive(OWNER, "j", "S", cancel).ack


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
        state=st.sampled_from(["running", "uploading", "done", "cancelled", "failed"]),
    )
    def message(self, sender: str, revision: int, progress: int, foreign: bool, state: str) -> None:
        actor = replace(OWNER, device="foreign") if foreign else OWNER
        before = self.job.restart()
        update = Update(revision, state, progress)
        reply = self.job.receive(actor, "j", sender, update)
        if foreign or revision < self.high:
            assert reply.outcome == ("denied" if foreign else "stale")
            assert self.job == before
        elif revision > self.high:
            if sender == "S" and not before.conflict:
                self.high = revision
                assert reply.ack and self.job.intent == update
            elif sender == "D":
                assert reply.outcome == "readback"
            else:
                assert reply.outcome == "conflict"
        else:
            prior = before.intent if sender == "S" else before.checkpoint
            if prior == update:
                assert reply.outcome == "duplicate" and reply.ack
            elif sender == "S":
                assert reply.outcome == "conflict"
            elif prior and prior.state in ("done", "cancelled", "failed"):
                assert reply.outcome == "readback"
            elif prior and progress < prior.progress:
                assert reply.outcome == "readback"
            else:
                assert reply.ack and self.job.checkpoint == update
        if not reply.ack:
            assert before.intent == self.job.intent and before.checkpoint == self.job.checkpoint

    @rule()
    def restart(self) -> None:
        self.job = self.job.restart()

    @rule(device_revision=st.integers(0, 5))
    def readback(self, device_revision: int) -> None:
        if self.job.resolve(OWNER, "job.status", "j", device_revision) == "revision+1":
            self.high = max(self.high, device_revision) + 1
            assert self.job.receive(OWNER, "j", "S", replace(ASSIGN, revision=self.high)).ack

    @invariant()
    def durable_high_water(self) -> None:
        assert self.job.restart() == self.job
        check_revision(self.job, self.high)


TestJobs = Jobs.TestCase
TestJobs.settings = settings.get_profile("mikrobi")
