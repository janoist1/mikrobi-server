"""The same qualification in real time on the monotonic clock, and once over real sockets.

Half of the envelope is injected, so that a shared runner has the other half.
native.py measures the full envelope and prints the tails.
"""

from collections.abc import Callable

import pytest

from mikrobi.providers.cancel.report import Report
from tests.sv_054.bench import LATE_US, PASS_US, Loop
from tests.sv_054.scenario import Case, Fault, judge
from tests.sv_054.test_cooperative import ALL
from tests.sv_054.wire import judge_wire

LATE, PASS = LATE_US // 2, PASS_US // 2


def settled(measure: Callable[[], tuple[Report, Loop]]) -> Report:
    """Repeat only a failure that the runner's own scheduling can explain."""
    for _ in range(5):
        report, loop = measure()
        if not report.failures or loop.inside:
            return report
    pytest.fail(f"no run inside the envelope: {loop.max_late} us late, {loop.max_pass} us passes")


@pytest.mark.parametrize("blocked", ["", "ack"])
def test_all_adapters_in_real_time(blocked: str) -> None:
    def measure() -> tuple[Report, Loop]:
        case = Case(ALL.stages, blocked)
        report, _, loop = judge(case, wall=True, late_us=LATE, pass_us=PASS)
        return report, loop

    report = settled(measure)
    assert not report.failures
    assert [stop.provider for stop in report.stops] == ["asr", "model", "tts"]


def test_own_limit_in_real_time() -> None:
    """The recognizer is closed microseconds before the turn is fenced."""

    def measure() -> tuple[Report, Loop]:
        case = Case((("asr", "final"),), trigger="provider")
        report, _, loop = judge(case, wall=True, late_us=LATE, pass_us=PASS)
        return report, loop

    report = settled(measure)
    assert not report.failures and report.stops[0].dispatched_us == 0


@pytest.mark.parametrize(
    ("fault", "failure"),
    [
        (Fault.BLOCKS, "abort step blocked the loop for "),
        (Fault.SLOW, "{} dispatch after "),
        (Fault.JOB, "local quiescence never happened"),
    ],
)
@pytest.mark.parametrize("provider", ["asr", "model", "tts"])
def test_faulty_hook_fails_in_real_time(provider: str, fault: Fault, failure: str) -> None:
    case = Case(ALL.stages, faulty=provider, fault=fault)
    report, _, _ = judge(case, wall=True, late_us=LATE, pass_us=PASS)
    expected = failure.replace("{}", provider)
    assert any(found.startswith(expected) for found in report.failures), report.failures


@pytest.mark.parametrize("blocked", ["", "control", "ack"])
def test_real_sockets(blocked: str) -> None:
    """A robot that stops reading, and a provider that sees its connection go."""
    seen = 0

    def measure() -> tuple[Report, Loop]:
        nonlocal seen
        case = Case((("model", "wire"),), blocked)
        report, seen, loop = judge_wire(case, late_us=LATE, pass_us=PASS)
        return report, loop

    report = settled(measure)
    assert not report.failures and 0 < seen < 1_000_000
