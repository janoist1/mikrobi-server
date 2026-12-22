"""R1–R4. Exercise every crash boundary and real transition mutants."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from contracts.services.check import read
from tests.pr_016.release import Release
from tools.schema.validator import Object

CASES = read(Path("contracts/services/vectors/release.json"))["cases"]
OFFER = CASES[0]["steps"][0]["manifest"]
FORWARD = {
    "idle": "offer",
    "offered": "download",
    "downloading": "finish",
    "verified": "select",
    "selected": "boot-candidate",
    "pending-boot": "healthy",
}


def check_slots(state: Release) -> None:
    assert state.marker == Release().marker, "NVS erased"
    assert any(slot.valid and slot.confirmed and slot.content for slot in state.slots), (
        "lost fallback"
    )
    running = state.slots[state.running]
    assert running.valid and running.content, "unverified boot"
    assert running.confirmed or state.phase == "pending-boot"
    assert state.slots[state.selected].valid, "unverified selection"
    if state.phase in ("selected", "pending-boot"):
        assert state.manifest
        assert sha256(state.slots[state.selected].content).hexdigest() == state.manifest["sha256"]


def check_release(state: Release) -> None:
    check_slots(state)
    assert state.step("server-down") == state, "server changed health"
    if state.phase == "selected":
        candidate = state.step("boot-candidate")
        assert candidate.phase == "pending-boot" and candidate.running == state.selected
        assert not candidate.slots[candidate.running].confirmed
        fallback = state.step("boot-previous")
        assert fallback.outcome == "rolled-back" and fallback.running == state.running
        return
    recovered = state.step("reset")
    if state.phase == "pending-boot" and state.slots[state.running].confirmed:
        assert recovered == state.conclude("confirmed")
    elif state.phase == "pending-boot":
        assert recovered.outcome == "rolled-back" and recovered.running != state.running, (
            "no rollback"
        )
    elif state.phase == "downloading":
        assert recovered.attempts == state.attempts + 1
        assert recovered.phase == ("idle" if recovered.attempts == 3 else "offered")
    else:
        assert recovered == state


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_release_vectors(case: Object) -> None:
    state = Release()
    check_slots(state)
    for step in case["steps"]:
        if "elapsed_ms" in step:
            state = state.health(step["action"] == "healthy", step["elapsed_ms"])
        else:
            state = state.step(step["action"], step.get("manifest"), step.get("image", "").encode())
        assert state.phase == step["expect"]
        if state.phase == "pending-boot" and step["action"] in ("boot-candidate", "mark-valid"):
            assert state.slots[state.running].confirmed == (step["action"] == "mark-valid")
        for field in ("last", "outcome", "attempts", "running", "selected"):
            if field in step:
                assert getattr(state, field) == step[field]
        check_slots(state)


def test_release_boundaries() -> None:
    state = Release()
    assert state.step("offer", OFFER | {"pack": "foreign"}).phase == "idle"
    state = state.step("offer", OFFER).step("download")
    assert state.step("select") == state
    failed = state.step("timeout").step("withdraw").step("offer", OFFER)
    assert failed.attempts == 1
    state = state.step("finish", image=b"abc").step("select")
    assert state.running == 0 and state.selected == 1
    state = state.step("boot-candidate")
    assert state.health(True, 30000).outcome == "confirmed"
    assert state.health(True, 30001).outcome == "rolled-back"
    assert state.health(False, 1).outcome == "rolled-back"
    assert state.step("server-down").step("healthy").running == 1


@pytest.mark.parametrize("fault", ["NVS erased", "lost fallback", "unverified boot", "no rollback"])
def test_release_mutants(fault: str) -> None:
    class Mutant(Release):
        def step(self, event: str, manifest: Object | None = None, image: bytes = b"") -> Release:
            result = super().step(event, manifest, image)
            if event == "download" and self.phase == "offered":
                if fault == "NVS erased":
                    return replace(result, marker=0)
                if fault == "lost fallback":
                    return replace(result, slots=(result.slots[1], result.slots[1]))
                if fault == "unverified boot":
                    return replace(result, running=1)
            if fault == "no rollback" and self.phase == "pending-boot" and event == "reset":
                return self
            return result

    state: Release = Mutant()
    with pytest.raises(AssertionError, match=fault):
        for event in FORWARD.values():
            state = state.step(event, OFFER, b"abc")
            check_release(state)


class Releases(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.state = Release()

    @rule()
    def advance(self) -> None:
        state = self.state
        image = b"abc" if state.slots[state.running].content != b"abc" else b"def"
        manifest = OFFER | dict(selection=state.last + 1, sha256=sha256(image).hexdigest())
        self.state = state.step(FORWARD[state.phase], manifest, image)
        assert self.state.phase != state.phase

    @rule(
        event=st.sampled_from(
            [
                "boot-previous",
                "timeout",
                "stall",
                "withdraw",
                "replace",
                "server-down",
                "select",
                "fail",
                "finish",
                "healthy",
                "mark-valid",
                "erase",
            ]
        )
    )
    def fault_or_reorder(self, event: str) -> None:
        before = self.state
        self.state = before.step(event, image=b"bad")
        if event == "select" and before.phase != "verified":
            assert self.state == before
        if before.phase == "downloading" and event in ("reset", "timeout", "stall", "finish"):
            assert self.state.attempts == before.attempts + 1
        assert self.state.last >= before.last

    @rule(candidate=st.booleans())
    def crash(self, candidate: bool) -> None:
        if self.state.phase == "selected":
            self.state = self.state.step("boot-candidate" if candidate else "boot-previous")
        else:
            self.state = self.state.step("reset")

    @invariant()
    def boot_safety(self) -> None:
        check_release(self.state)
        if self.state.phase == "idle" and self.state.last >= 0:
            assert self.state.step("offer", OFFER | dict(selection=self.state.last)) == self.state


TestReleases = Releases.TestCase
TestReleases.settings = settings.get_profile("mikrobi")
