"""R1–R4. Exercise every event, including reset, on both sides of each commit."""

from dataclasses import replace

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.pr_016.release import Release

PATH = ["idle", "offered", "downloading", "verified", "pending-boot", "confirmed"]
STEPS = ["offer", "download", "verify", "activate", "healthy"]
EDGES = dict(zip(PATH[:-1], STEPS, strict=True))
EVENTS = [*STEPS, "fail", "timeout", "reset", "server-down", "erase", "corrupt", "incompatible"]


def check_release(state: Release) -> None:
    assert state.fallback_valid, "lost compatible fallback"
    assert not state.erased, "NVS erased"
    assert not state.running_candidate or state.verified, "unverified boot"
    assert state.running_candidate == (state.phase in ("pending-boot", "confirmed"))
    assert state.step("server-down") == state, "remote failure changed local health"
    recovered = state.step("reset")
    if state.phase == "pending-boot":
        assert recovered.phase == "rolled-back" and not recovered.running_candidate, "no rollback"
    elif state.phase == "downloading":
        assert recovered == Release("offered")
    else:
        assert recovered == state


@pytest.mark.parametrize("decision", ["healthy", "fail", "timeout", "reset"])
def test_release_boundaries(decision: str) -> None:
    state = Release()
    for event, expected in zip(STEPS[:-1], PATH[1:-1], strict=True):
        check_release(state)
        assert state.step("incompatible") == state
        assert state.step("corrupt") == state
        assert state.step("erase") == state
        if not state.verified:
            assert state.step("activate") == state
        state = state.step(event)
        assert state.phase == expected
    check_release(state)
    assert state.health(True, 30000).phase == "confirmed"
    assert state.health(True, 30001).phase == "rolled-back"
    assert state.health(False, 1).phase == "rolled-back"
    state = state.step("server-down").step(decision)
    assert state.phase == ("confirmed" if decision == "healthy" else "rolled-back")
    check_release(state)


@pytest.mark.parametrize(
    ("mutant", "reason"),
    [
        (replace(Release(), fallback_valid=False), "lost compatible fallback"),
        (replace(Release(), erased=True), "NVS erased"),
        (replace(Release("pending-boot"), running_candidate=True), "unverified boot"),
    ],
)
def test_release_mutants(mutant: Release, reason: str) -> None:
    with pytest.raises(AssertionError, match=reason):
        check_release(mutant)


class Releases(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.state = Release()

    @rule()
    def advance(self) -> None:
        phase = self.state.phase
        if phase in EDGES:
            self.state = self.state.step(EDGES[phase])
            assert self.state.phase == PATH[PATH.index(phase) + 1]

    @rule(event=st.sampled_from(EVENTS))
    def fault_or_reorder(self, event: str) -> None:
        before = self.state
        self.state = before.step(event)
        if before.phase == "pending-boot" and event in ("fail", "timeout", "reset"):
            assert self.state.phase == "rolled-back"
        elif event not in (EDGES.get(before.phase), "reset"):
            assert self.state == before

    @rule()
    def crash(self) -> None:
        self.state = self.state.step("reset")

    @invariant()
    def boot_safety(self) -> None:
        check_release(self.state)


TestReleases = Releases.TestCase
TestReleases.settings = settings.get_profile("mikrobi")
