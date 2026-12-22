"""Check test registration and actual execution in the locked pytest run."""

import json
import signal
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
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
EXECUTION: Any = vars(core)["StateForActualGivenExecution"]  # Created once per property run.
REQUIRED_PROPERTIES = {
    "tests/test_gate_smoke.py::test_positive": "property",
    "tests/test_gate_smoke.py::TestSignCounter::runTest": "stateful",
}
REQUIRED_TESTS = {
    *REQUIRED_PROPERTIES,
    "tests/test_quality.py::test_external_network_is_blocked",
    "tests/test_quality.py::test_loopback_works",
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
    def __init__(self, output: Path):
        self.output = output
        self.passed: set[str] = set()
        self.skipped: set[str] = set()
        self.collected: set[str] = set()
        self.collection_omissions = 0
        self.examples: dict[str, int] = {}

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        self.collection_omissions += int(report.skipped)

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.collection_omissions += len(items)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if self.collection_omissions:
            raise pytest.UsageError(f"collection omissions: {self.collection_omissions}")
        self.collected = {item.nodeid for item in session.items}
        if missing := REQUIRED_TESTS - self.collected:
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

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, object, object]:
        previous = signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, 20)
        try:
            return (yield)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    @contextmanager
    def observing(self, item: pytest.Item, required: bool = False) -> Iterator[None]:
        """Hold every property that runs in this phase, on any thread, to the example minimum."""
        stats_collector = cast(DynamicVariable[Callable[[StatisticsDict], None] | None], collector)
        prior = stats_collector.value
        execution: Any = vars(core)[EXECUTION.__name__]
        started: list[None] = []
        observed: list[int] = []

        def start(state: Any, *args: Any, **kwargs: Any) -> None:
            started.append(None)
            execution.__init__(state, *args, **kwargs)

        def observe(stats: StatisticsDict) -> None:
            observed.append(valid_examples(stats))
            if prior is not None:
                prior(stats)

        with (
            patch.object(
                core,
                EXECUTION.__name__,
                type(EXECUTION.__name__, (execution,), {"__init__": start}),
            ),
            patch.object(stats_collector, "default", observe),
            stats_collector.with_value(observe),
        ):
            yield
        # Explicit examples alone and an unfinished run leave no statistics and count as zero.
        observed += [0] * max(len(started) - len(observed), int(required and not observed))
        for count in observed:
            enforce_examples(item.nodeid, count)
            self.examples[item.nodeid] = min(count, self.examples.get(item.nodeid, count))

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> Generator[None, object, None]:
        with self.observing(item):
            yield

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, object, None]:
        is_property = isinstance(item, pytest.Function) and is_hypothesis_test(item.obj)
        with self.observing(item, is_property or item.nodeid in REQUIRED_PROPERTIES):
            yield

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_teardown(self, item: pytest.Item) -> Generator[None, object, None]:
        with self.observing(item):
            yield

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self.passed.add(report.nodeid)
        if report.skipped:  # A subtest reports its skip under the ID of the enclosing test.
            self.skipped.add(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus:
            return
        incomplete = (self.collected - self.passed) | self.skipped
        if incomplete or REQUIRED_PROPERTIES.keys() - self.examples.keys():
            print(f"Test gate: incomplete tests {sorted(incomplete)}")
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            return
        self.output.write_text(
            json.dumps(
                {
                    "collected": len(self.collected),
                    "passed": len(self.passed),
                    "minimum_examples": min(self.examples.values()),
                    "properties": len(self.examples),
                }
            )
        )
