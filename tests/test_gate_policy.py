"""The test gate against real pytest runs, and the completeness of the loop capability list."""

import asyncio
import sys
from typing import Any, cast

import pytest
from hypothesis import core
from hypothesis.statistics import collector
from hypothesis.utils.dynamicvariables import DynamicVariable

from tools.gates import test_policy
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
    # The gate that runs this test would otherwise count the synthetic properties too.
    monkeypatch.setattr(core, "StateForActualGivenExecution", test_policy.EXECUTION)
    with cast(DynamicVariable[Any], collector).with_value(None):
        result = pytester.runpytest_inprocess(
            "-p", "no:cacheprovider", "-p", "no:asyncio", plugins=[GateTestPolicy(output)]
        )
    assert output.exists() == (result.ret == pytest.ExitCode.OK)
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


def test_a_skipped_subtest_fails(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The last value never occurs, so only the policy decides. One property keeps the counts valid.
    passing = PROPERTY.format(examples=200, before="pass", inside="check()", after="pass")
    assert accepts(pytester, monkeypatch, passing + SUBTESTS.format(skipped=3))
    assert not accepts(pytester, monkeypatch, passing + SUBTESTS.format(skipped=1))
