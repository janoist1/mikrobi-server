"""The test gate against real pytest runs, and the completeness of the loop capability list."""

import asyncio
import json
import re
import subprocess
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from coverage import Coverage
from coverage.exceptions import CoverageException, CoverageWarning

from tools.gates import run_tests, test_policy
from tools.gates.inventory import ROOT
from tools.gates.source import LOOP_CAPABILITIES
from tools.gates.test_policy import TestPolicy as GateTestPolicy

# These neither reach a peer or a file nor start a process.
HARMLESS_LOOP_METHODS = """
    add_signal_handler call_at call_exception_handler call_later call_soon call_soon_threadsafe
    close create_future create_task default_exception_handler get_debug get_exception_handler
    get_task_factory is_closed is_running remove_reader remove_signal_handler remove_writer
    run_forever run_in_executor run_until_complete set_debug set_default_executor
    set_exception_handler set_task_factory shutdown_asyncgens shutdown_default_executor stop time
""".split()

PROPERTY = """
from threading import Thread

import pytest
from hypothesis import Phase, example, given, settings, strategies as st

@settings(max_examples={examples}, database=None)
@given(st.integers())
def check(_value):
    pass

@settings(phases=[Phase.explicit])
@example(1)
@given(st.integers())
def explicit_only(_value):
    pass

def check_in_thread():
    worker = Thread(target=check)
    worker.start()
    worker.join()

@pytest.fixture
def checked():
    {before}
    yield
    {after}

def test_uses_the_fixture(checked):
    {inside}
"""
SPANNING = """
from threading import Event

@pytest.fixture
def release():
    first, go = Event(), Event()

    @settings(max_examples={examples}, database=None, deadline=None)
    @given(st.integers())
    def slow(_value):
        first.set()
        assert go.wait(5)

    worker = Thread(target=slow)
    worker.start()
    assert first.wait(5)
    yield go
    worker.join()

def test_releases_the_worker(release):
    release.set()
"""
SUBTESTS = """
import pytest

def test_variants(subtests):
    for value in range(3):
        with subtests.test(value=value):
            if value == {skipped}:
                pytest.skip("variant")
"""


def test_every_loop_method_is_classified() -> None:
    public = {name for name in dir(asyncio.AbstractEventLoop) if not name.startswith("_")}
    assert public - LOOP_CAPABILITIES == set(HARMLESS_LOOP_METHODS)
    # These two belong to the streams module, not to the loop.
    assert LOOP_CAPABILITIES - public == {"open_connection", "start_server"}


def accepts(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, source: str) -> bool:
    monkeypatch.setattr(test_policy, "REQUIRED_PROPERTIES", {})
    monkeypatch.setattr(test_policy, "REQUIRED_TESTS", set())
    monkeypatch.setattr(sys, "dont_write_bytecode", True)  # Two variants can share size and mtime.
    pytester.makepyfile(source)
    output = pytester.path / "tests.json"
    output.unlink(missing_ok=True)
    result = pytester.runpytest_inprocess(
        "-p", "no:cacheprovider", "-p", "no:asyncio", plugins=[GateTestPolicy(output)]
    )
    assert output.exists() == (result.ret == pytest.ExitCode.OK)
    if not output.exists():  # Only the policy may refuse the run.
        assert re.search(
            "passing generated examples, requires 200|incomplete tests", str(result.stdout)
        )
    return output.exists()


@pytest.mark.parametrize("call", ["check()", "check_in_thread()"])
@pytest.mark.parametrize("phase", ["before", "inside", "after"])
def test_properties_count_in_every_phase(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, phase: str, call: str
) -> None:
    body = dict.fromkeys(("before", "inside", "after"), "pass") | {phase: call}
    assert accepts(pytester, monkeypatch, PROPERTY.format(examples=200, **body))
    assert not accepts(pytester, monkeypatch, PROPERTY.format(examples=2, **body))


@pytest.mark.parametrize("calls", ["explicit_only()", "check(); explicit_only()"])
def test_explicit_examples_alone_fail(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, calls: str
) -> None:
    source = PROPERTY.format(examples=200, before=calls, inside="check()", after="pass")
    assert not accepts(pytester, monkeypatch, source)


def test_a_property_may_span_phases(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = PROPERTY.format(examples="{examples}", before="pass", inside="pass", after="pass")
    source += SPANNING
    assert accepts(pytester, monkeypatch, source.replace("{examples}", "200"))
    assert not accepts(pytester, monkeypatch, source.replace("{examples}", "2"))


def test_a_skipped_subtest_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The last value never occurs, so only the policy decides. One property keeps the counts valid.
    passing = PROPERTY.format(examples=200, before="pass", inside="check()", after="pass")
    assert accepts(pytester, monkeypatch, passing + SUBTESTS.format(skipped=3))
    assert not accepts(pytester, monkeypatch, passing + SUBTESTS.format(skipped=1))


class FakeChildren:
    """Stand in for the spawned children, which the audit hook denies inside the test run."""

    def __init__(self) -> None:
        self.folders = {name: [f"tests/{name}/test_a.py::test_{name}"] for name in "abcd"}
        self.spoil: Callable[[Path, dict[str, Any]], int] = lambda child, outcome: 0
        self.finished: list[str] = []
        self.together = Barrier(2)
        self.combined: list[Path] = []

    def run(self, command: list[str], **options: Any) -> Any:
        child, paths = Path(command[4]), command[5:]
        assert command[1:4] == ["-m", "tools.gates.run_tests", "--child"]
        assert options["timeout"] == 180 and options["cwd"] == ROOT
        assert options["env"]["COVERAGE_FILE"] == str(child / ".coverage")
        assert "PYTEST_ADDOPTS" not in options["env"]
        if child.name.startswith("group"):
            self.together.wait(5)  # Both groups run at the same time.
        elif child.name.startswith("alone"):
            assert {"group-1", "group-2"} <= set(self.finished)
        tests = [
            t for n, ts in self.folders.items() for t in ts if not paths or f"tests/{n}" in paths
        ]
        outcome = {
            "collected": tests,
            "passed": tests.copy() if paths else [],
            "examples": dict.fromkeys(tests, 200),
        }
        (child / ".coverage").write_text("data")
        options["stdout"].write(f"output of {child.name}\n".encode())
        (child / "started").write_text(f"last test of {child.name}")
        self.finished.append(child.name)
        status = self.spoil(child, outcome)
        if not (child / "no-report").exists():
            (child / "tests.json").write_text(json.dumps(outcome))
        return subprocess.CompletedProcess(command, status)

    def combine(self, run: Path, data: list[Path]) -> Path:
        self.combined = data
        return run / "coverage.json"


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> FakeChildren:
    fake = FakeChildren()
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(run_tests, "prepare_loopback_tls", lambda run: None)
    monkeypatch.setattr(run_tests, "combine_coverage", fake.combine)
    monkeypatch.setattr(run_tests, "GROUPS", (("tests/a",), ("tests/b",)))
    monkeypatch.setattr(run_tests, "REQUIRED_TESTS", {"tests/c/test_a.py::test_c"})
    monkeypatch.setattr(run_tests, "REQUIRED_PROPERTIES", {"tests/d/test_a.py::test_d": "property"})
    return fake


def test_unlisted_folders_run_alone_after_the_groups(
    children: FakeChildren, tmp_path: Path
) -> None:
    _, counts = run_tests.run_suite(tmp_path)
    assert children.finished[0] == "collection" and children.finished[3:] == ["alone-1", "alone-2"]
    names = ["group-1", "group-2", "alone-1", "alone-2"]
    assert children.combined == [tmp_path / name / ".coverage" for name in names]
    assert counts == {"collected": 4, "passed": 4, "minimum_examples": 200, "properties": 4}


@pytest.mark.parametrize("name", ["collection", "group-2", "alone-1"])
@pytest.mark.parametrize("fault", ["fails", "dies", "times out"])
def test_a_failed_child_shows_its_output_and_last_test(
    children: FakeChildren,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    fault: str,
) -> None:
    def spoil(child: Path, outcome: dict[str, Any]) -> int:
        if child.name != name:
            return 0
        if fault == "times out":
            raise subprocess.TimeoutExpired("pytest", 180)
        return 1 if fault == "fails" else -11

    children.spoil = spoil
    with pytest.raises(ValueError, match=f"failed children: {name}$|the full collection failed"):
        run_tests.run_suite(tmp_path)
    printed = capsys.readouterr().out
    result = {"fails": "exit 1", "dies": "exit -11", "times out": "no result after 180 seconds"}
    assert f"output of {name}\nFAIL {name} " in printed
    assert f"{result[fault]}, last started test: last test of {name}\n" in printed
    assert printed.count("FAIL") == 1


@pytest.mark.parametrize("lost", [".coverage", "tests.json"])
def test_a_child_without_a_report_fails(
    children: FakeChildren, tmp_path: Path, capsys: pytest.CaptureFixture[str], lost: str
) -> None:
    def spoil(child: Path, outcome: dict[str, Any]) -> int:
        if child.name == "alone-2":
            (child / ".coverage").unlink() if lost == ".coverage" else (child / "no-report").touch()
        return 0

    children.spoil = spoil
    with pytest.raises(ValueError, match="failed children: alone-2$"):
        run_tests.run_suite(tmp_path)
    assert "did not produce both reports, last started test: last" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda own: own.update(collected=[], passed=[]), "group-1: collected no tests"),
        (lambda own: own["collected"].append("tests/b/test_a.py::test_b"), "more than one child"),
        (lambda own: own["collected"].append("tests/a/test_a.py::new"), "differ from the full"),
        (lambda own: own.update(collected=["tests/a/test_a.py::other"]), "differ from the full"),
        (lambda own: own.update(passed=[]), "tests did not pass"),
    ],
)
def test_the_children_must_equal_the_full_collection(
    children: FakeChildren, tmp_path: Path, change: Callable[[dict[str, Any]], None], message: str
) -> None:
    def spoil(child: Path, outcome: dict[str, Any]) -> int:
        if child.name == "group-1":
            change(outcome)
        return 0

    children.spoil = spoil
    with pytest.raises(ValueError, match=message):
        run_tests.run_suite(tmp_path)


@pytest.mark.parametrize("registry", ["REQUIRED_TESTS", "REQUIRED_PROPERTIES"])
def test_the_union_needs_every_required_test(
    children: FakeChildren, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: str
) -> None:
    monkeypatch.setattr(run_tests, registry, {"tests/a/test_a.py::removed": "property"})
    with pytest.raises(ValueError, match="missing required tests.*removed"):
        run_tests.run_suite(tmp_path)


@pytest.mark.parametrize(
    ("groups", "message"),
    [
        ((("tests/a",), ("tests/a", "tests/b")), "disjoint"),
        ((("tests/a",), ()), "must not be empty"),
        ((("tests/a", "tests/gone"),), "without tests.*gone"),
    ],
)
def test_the_groups_must_be_disjoint_and_current(
    monkeypatch: pytest.MonkeyPatch, groups: tuple[tuple[str, ...], ...], message: str
) -> None:
    monkeypatch.setattr(run_tests, "GROUPS", groups)
    with pytest.raises(ValueError, match=message):
        run_tests.partition(["tests/a/test_a.py::test_a", "tests/b/test_a.py::test_b"])


def test_unusable_coverage_data_and_report_warnings_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "data").write_text("not a database")
    with pytest.raises((CoverageException, CoverageWarning)):
        run_tests.combine_coverage(tmp_path, [tmp_path / "data"])

    def warn(self: Coverage, outfile: str) -> None:
        warnings.warn("synthetic report warning", CoverageWarning, stacklevel=1)

    monkeypatch.setattr(Coverage, "combine", lambda self, paths, strict, keep: None)
    monkeypatch.setattr(Coverage, "json_report", warn)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # The parent has no pytest filter to rely on.
        with pytest.raises(CoverageWarning, match="synthetic report warning"):
            run_tests.combine_coverage(tmp_path, [])
