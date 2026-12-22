"""Check test registration and actual execution in the locked pytest run."""

import json
import signal
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from hypothesis import core, is_hypothesis_test
from hypothesis.internal.conjecture.engine import StatisticsDict
from hypothesis.stateful import RuleBasedStateMachine
from hypothesis.statistics import collector
from hypothesis.utils.dynamicvariables import DynamicVariable

MIN_EXAMPLES = 200
COLLECTOR = cast(DynamicVariable[Callable[[StatisticsDict], None] | None], collector)
EXECUTION: Any = vars(core)["StateForActualGivenExecution"]  # Created once per property run.
REQUIRED_PROPERTIES = {
    "tests/test_gate_smoke.py::test_positive": "property",
    "tests/test_gate_smoke.py::TestSignCounter::runTest": "stateful",
    "tests/sv_019/test_control.py::test_round_trip": "property",
    "tests/sv_019/test_negotiation.py::test_shared_limits": "property",
    "tests/sv_022/test_reference.py::test_histories_match_the_reference": "property",
    "tests/sv_020/test_media.py::test_round_trip": "property",
    "tests/sv_020/test_walk.py::TestWalk::runTest": "stateful",
    "tests/sv_021/test_shape.py::test_shapes_agree_with_the_schema": "property",
}
REQUIRED_TESTS = {
    *REQUIRED_PROPERTIES,
    "tests/test_quality.py::test_external_network_is_blocked",
    "tests/test_quality.py::test_loopback_works",
    "tests/sv_011/test_codec.py::test_stream_history",
    "tests/sv_011/test_policy.py::test_native_load_is_file_and_library_scoped",
    "tests/sv_012/test_sdk.py::test_pinned_sdk_builds_the_recognizer_offline",
    "tests/sv_012/test_sdk.py::test_real_recognition_cannot_start",
    "tests/sv_012/test_sdk.py::test_native_load_is_file_and_library_scoped",
    "tests/sv_019/test_admission.py::test_silent_timeout",
    "tests/sv_019/test_admission.py::test_replacement_at_commit",
    "tests/sv_019/test_admission.py::test_native_scope_and_commit",
    "tests/sv_022/test_ownership.py::test_replacement_fences_before_the_claim_returns",
    "tests/sv_022/test_ownership.py::test_window_equality[60000000-context]",
    "tests/sv_022/test_ownership.py::test_forged_and_future_turns[3-expired]",
    "tests/sv_020/test_media.py::test_retired_payload_is_never_inspected",
    "tests/sv_021/test_vectors.py::test_no_vector_is_missing",
    "tests/sv_021/test_adapter.py::test_no_audio_before_the_begin_is_out",
    "tests/sv_021/test_conversation.py::test_next_capture_follows_the_final_drain",
}


def valid_examples(stats: StatisticsDict) -> int:
    generated = stats.get("generate-phase")
    return sum(case["status"] == "valid" for case in generated["test-cases"]) if generated else 0


def enforce_examples(nodeid: str, count: int) -> None:
    if count < MIN_EXAMPLES:
        raise ValueError(f"{nodeid}: {count} passing generated examples, requires {MIN_EXAMPLES}")


def timeout(_signum: int, _frame: object) -> None:
    pytest.fail("test exceeded 20 second wall timeout", pytrace=False)


class TestPolicy:
    """Check one pytest run. Only a `whole` run must hold every required test."""

    def __init__(self, output: Path, whole: bool = True):
        self.output = output
        self.whole = whole
        self.passed: set[str] = set()
        self.skipped: set[str] = set()
        self.collected: set[str] = set()
        self.collection_omissions = 0
        self.examples: dict[str, int] = {}
        self.started = 0
        self.observed: list[int] = []

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        self.collection_omissions += int(report.skipped)

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.collection_omissions += len(items)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if self.collection_omissions:
            raise pytest.UsageError(f"collection omissions: {self.collection_omissions}")
        self.collected = {item.nodeid for item in session.items}
        if self.whole and (missing := REQUIRED_TESTS - self.collected):
            raise pytest.UsageError(f"missing required tests: {sorted(missing)}")
        if len(self.collected) != len(session.items):
            raise pytest.UsageError("duplicate collected test IDs")
        for item in session.items:
            if expected := REQUIRED_PROPERTIES.get(item.nodeid):
                obj = item.obj if isinstance(item, pytest.Function) else None
                machine: object = getattr(obj, "_hypothesis_state_machine_class", None)
                stateful = isinstance(machine, type) and issubclass(machine, RuleBasedStateMachine)
                if not is_hypothesis_test(obj) or stateful != (expected == "stateful"):
                    raise pytest.UsageError(f"{item.nodeid}: required {expected} test")

    def observe(self, stats: StatisticsDict) -> None:
        self.observed.append(valid_examples(stats))

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, object, object]:
        self.started = 0
        self.observed = []

        def start(state: Any, *args: Any, **kwargs: Any) -> None:
            self.started += 1
            EXECUTION.__init__(state, *args, **kwargs)

        counted = type(EXECUTION.__name__, (EXECUTION,), {"__init__": start})
        previous = signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, 20)
        try:
            # The default reaches every thread, the value only this one.
            with (
                patch.object(core, EXECUTION.__name__, counted),
                patch.object(COLLECTOR, "default", self.observe),
                COLLECTOR.with_value(self.observe),
            ):
                return (yield)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_call(self) -> Generator[None, object, object]:
        report = COLLECTOR.value  # The Hypothesis plugin replaces the collector for its own tests.

        def observe(stats: StatisticsDict) -> None:
            self.observe(stats)
            if report is not None and report != self.observe:
                report(stats)

        with COLLECTOR.with_value(observe):
            return (yield)

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_teardown(self, item: pytest.Item) -> Generator[None, object, None]:
        """Hold every property that ran for this test, in any phase or thread, to the minimum."""
        yield
        is_property = isinstance(item, pytest.Function) and is_hypothesis_test(item.obj)
        required = is_property or item.nodeid in REQUIRED_PROPERTIES
        # Explicit examples alone and an unfinished run leave no statistics and count as zero.
        missing = max(self.started, int(required)) - len(self.observed)
        for count in self.observed + [0] * missing:
            enforce_examples(item.nodeid, count)
            self.examples[item.nodeid] = min(count, self.examples.get(item.nodeid, count))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self.passed.add(report.nodeid)
        if report.skipped:  # A subtest reports its skip under the ID of the enclosing test.
            self.skipped.add(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus:
            return
        # A shard owes only the properties it collected. The parent checks the union.
        required = {test for test in REQUIRED_PROPERTIES if self.whole or test in self.collected}
        incomplete = (
            (self.collected - self.passed) | self.skipped | (required - self.examples.keys())
        )
        if incomplete and session.config.option.collectonly is not True:
            print(f"Test gate: incomplete tests {sorted(incomplete)}")
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            return
        outcome = {
            "collected": sorted(self.collected),
            "passed": sorted(self.passed),
            "examples": self.examples,
        }
        self.output.write_text(json.dumps(outcome))
