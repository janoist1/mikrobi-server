"""Reproduce the silent gate bypasses with synthetic inputs."""

import asyncio
import socket
import subprocess
import sys
import warnings
from copy import deepcopy
from importlib.metadata import PathDistribution
from pathlib import Path
from unittest.mock import Mock

import pytest
from mypy import api

from tools.gates.coverage_budget import CoveragePolicy, branch_targets, check, counts, evaluate
from tools.gates.dependencies import (
    digest,
    load,
    validate_actions,
    validate_artifacts,
    validate_installation,
    validate_notice_files,
    validate_terms,
)
from tools.gates.inventory import ROOT, inventory, is_authored, size_check
from tools.gates.network import NetworkBlocked
from tools.gates.run_tests import CONFIG, clean_env, require_reports, validate_test_counts
from tools.gates.source import check_edges, check_exclusions
from tools.gates.test_policy import TestPolicy as GateTestPolicy
from tools.gates.test_policy import enforce_examples

SMOKE = Path("src/mikrobi/gate_smoke.py")


def test_reports_must_be_fresh_and_pytest_environment_is_sanitized(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="did not produce"):
        require_reports(tmp_path)
    (tmp_path / "coverage.json").write_text("{}")
    with pytest.raises(ValueError, match="did not produce"):
        require_reports(tmp_path)
    env = clean_env(
        {
            "PYTEST_ADDOPTS": "--no-cov",
            "PYTEST_PLUGINS": "blocked",
            "COVERAGE_PROCESS_START": "blocked",
            "TERM": "dumb",
        }
    )
    assert env == {"TERM": "dumb", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONNOUSERSITE": "1"}


@pytest.mark.parametrize("warning", ["CoverageWarning", "CovReportWarning"])
def test_coverage_finalization_warnings_fail(
    warning: str, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = "coverage.exceptions" if warning == "CoverageWarning" else "pytest_cov"
    monkeypatch.setenv("COVERAGE_FILE", str(pytester.path / ".coverage"))
    pytester.makeconftest(f"""
        import warnings
        from coverage import Coverage
        from {module} import {warning}

        original_report = Coverage.json_report

        def warn_at_finalization(self, *args, **kwargs):
            warnings.warn("synthetic coverage finalization", {warning}, stacklevel=1)
            return original_report(self, *args, **kwargs)

        Coverage.json_report = warn_at_finalization

        def pytest_unconfigure(config):
            Coverage.json_report = original_report
    """)
    pytester.makepyfile(finalization_fixture="VALUE = 1")
    probe = pytester.makepyfile("""
        from finalization_fixture import VALUE

        def test_probe():
            assert VALUE == 1
    """)
    with warnings.catch_warnings():
        warnings.resetwarnings()
        result = pytester.runpytest_inprocess(
            "-c",
            str(CONFIG),
            "-o",
            "addopts=",
            "-p",
            "pytest_cov.plugin",
            "-p",
            "pytest_asyncio.plugin",
            "--cov=finalization_fixture",
            "--cov-report=json",
            str(probe),
        )
    assert result.ret != pytest.ExitCode.OK
    result.stdout.fnmatch_lines([f"*{warning}: synthetic coverage finalization*"])


def test_skips_and_inconsistent_test_evidence_fail(tmp_path: Path) -> None:
    evidence = {"collected": 18, "passed": 18, "minimum_examples": 200, "properties": 2}
    validate_test_counts(evidence)
    for bad in (
        dict.fromkeys(evidence, 0),
        {**evidence, "passed": 4},
        {**evidence, "properties": 19},
        {**evidence, "minimum_examples": 199},
    ):
        with pytest.raises(ValueError, match="invalid test evidence counts"):
            validate_test_counts(bad)

    output = tmp_path / "tests.json"
    policy = GateTestPolicy(output)
    policy.passed = {f"test_{i}" for i in range(18)}
    policy.collected = policy.passed.copy()
    policy.examples = {
        "tests/test_gate_smoke.py::test_positive": 200,
        "tests/test_gate_smoke.py::TestSignCounter::runTest": 200,
    }
    for i in range(4, 18):
        policy.pytest_runtest_logreport(
            Mock(when="teardown", passed=False, skipped=True, nodeid=f"test_{i}")
        )
    session = Mock()
    policy.pytest_sessionfinish(session, 0)
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    assert not output.exists()


@pytest.mark.parametrize("omit", ["skip", "deselect"])
def test_collection_omissions_fail(pytester: pytest.Pytester, omit: str) -> None:
    pytester.makepyfile(test_kept="def test_kept(): pass")
    args = []
    if omit == "skip":
        pytester.makepyfile(test_omitted="import pytest\npytest.importorskip('synthetic_absent')")
    else:
        pytester.makepyfile(test_omitted="def test_omitted(): pass")
        args = ["-k", "kept"]
    output = pytester.path / "tests.json"
    result = pytester.runpytest_inprocess(*args, plugins=[GateTestPolicy(output)])
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*collection omissions: 1*"])
    assert not output.exists()


def test_coverage_floors_reject_invalid_numbers(tmp_path: Path) -> None:
    policy: CoveragePolicy = load("pyproject.toml")["tool"]["mikrobi"]["quality"]["coverage"]
    report = tmp_path / "unused.json"
    for floor in (float("nan"), float("inf"), -float("inf"), -1, 101, True):
        invalid_policies: tuple[CoveragePolicy, CoveragePolicy] = (
            {**policy, "statement_min": floor},
            {**policy, "branch_min": floor},
        )
        for invalid in invalid_policies:
            with pytest.raises(ValueError, match="coverage floor must be a finite number"):
                evaluate(report, invalid)


def test_missing_critical_targets_bad_counts_and_exclusions(tmp_path: Path) -> None:
    policy: CoveragePolicy = load("pyproject.toml")["tool"]["mikrobi"]["quality"]["coverage"]
    policy = {**policy, "branch_modules": [str(SMOKE)]}
    declarations = Path("src/mikrobi/sessions/core/types.py")
    authored = {
        SMOKE: {"covered_branches": 2, "num_branches": 2},
        declarations: {"covered_branches": 0, "num_branches": 0},
    }
    assert branch_targets(policy, authored) == {SMOKE}
    for critical in (
        "sessions/core/__init__.py",
        "sessions/abort/__init__.py",
        "sessions/core.py",
        "providers/cancel.py",
        "providers/cancel/__init__.py",
    ):
        target = Path("src/mikrobi") / critical
        authored[target] = {"covered_branches": 1, "num_branches": 2}
        with pytest.raises(ValueError, match="unregistered critical"):
            branch_targets(policy, authored)
        assert target in branch_targets(
            {**policy, "branch_modules": [str(SMOKE), str(target)]}, authored
        )
        del authored[target]
    with pytest.raises(ValueError, match="requires 90%"):
        check("initializer branches", 1, 2, 90)
    with pytest.raises(ValueError, match="zero denominator"):
        check("branches", 0, 0, 90)
    with pytest.raises(ValueError, match="requires 90%"):
        check("branches", 89, 100, 90)
    check("branches", 90, 100, 90)
    with pytest.raises(ValueError, match="invalid branch"):
        counts({"covered_branches": 2, "num_branches": 1}, "branch")
    (tmp_path / "mod.py").write_text("if True:  # pragma: no cover\n    pass\n")
    with pytest.raises(ValueError, match="forbidden coverage exclusion"):
        check_exclusions(tmp_path, [Path("mod.py")])


@pytest.mark.parametrize("observed", [0, 1, 2, 199])
def test_examples_below_floor_fail(observed: int) -> None:
    with pytest.raises(ValueError, match="requires 200"):
        enforce_examples("synthetic-property", observed)
    enforce_examples("synthetic-property", 200)


def test_dependency_policy_rejects_bad_terms_artifacts_and_missing_installations() -> None:
    policy = load("docs/quality/dependencies.toml")
    ruff = policy["packages"]["ruff"]
    for license_terms in ("MIT-0", "OR", "MIT AND", "MIT OR (MPL-2.0) Apache-2.0"):
        with pytest.raises(ValueError, match="unapproved license"):
            validate_terms("ruff", {**ruff, "license": license_terms})
    validate_terms("ruff", {**ruff, "license": "MIT OR (MPL-2.0 AND Apache-2.0)"})
    with pytest.raises(ValueError, match="unknown notice selector"):
        validate_terms("ruff", {**ruff, "notices": {"linuz:LICENSE": []}})
    with pytest.raises(ValueError, match="installed distribution mismatch"):
        validate_installation(policy, [], "mikrobi", "darwin")
    wheel = next(p for p in load("uv.lock")["package"] if p["name"] == "ruff")
    changed = deepcopy(wheel)
    changed["wheels"][0]["hash"] = "sha256:" + "f" * 64
    with pytest.raises(ValueError, match="artifact inventory differs"):
        validate_artifacts(changed, ruff)
    changed["wheels"][0]["url"] = "https://example.invalid/fixture.whl"
    with pytest.raises(ValueError, match="invalid artifact origin"):
        validate_artifacts(changed, ruff)


def test_extensionless_scripts_and_physical_lines(tmp_path: Path) -> None:
    path = Path("addon/build/hook")
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_bytes(b"#!/bin/sh\n" + b"# fixture\n" * 599)
    assert is_authored(tmp_path, path)
    size_check(tmp_path, [path])
    (tmp_path / path).write_bytes(b"#!/bin/sh\n" + b"# fixture\n" * 600)
    with pytest.raises(ValueError, match="601 physical lines"):
        size_check(tmp_path, [path])
    (tmp_path / path).write_bytes(b"#!/bin/sh\r" + b"# fixture\r" * 600)
    with pytest.raises(ValueError, match="use LF"):
        size_check(tmp_path, [path])


def test_inventory_rejects_new_roots_and_accepts_metadata_and_fixtures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = [
        Path("src/mikrobi/py.typed"),
        Path("addon/build/.dockerignore"),
        Path("tests/fixtures/golden/fixture.opus"),
        Path("docs/provenance/manifest.toml"),
        Path("tests/sv_004/fixtures/data.json"),
        Path("tests/SV-005/fixtures/deep/data.json"),
    ]
    for path in allowed:
        (tmp_path / path.parent).mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("{}\n" * 601)
    monkeypatch.setattr("tools.gates.inventory.git_paths", lambda _: allowed)
    assert inventory(tmp_path) == []
    for unknown in ("web/client.mts", "services/gate.pyx", "scripts/check.zig", "web/script.py"):
        path = tmp_path / unknown
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        monkeypatch.setattr("tools.gates.inventory.git_paths", lambda _, path=unknown: [Path(path)])
        with pytest.raises(ValueError, match="unclassified source"):
            inventory(tmp_path)


def test_executable_data_and_production_entry_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("contracts/tools/gen", "tests/fixtures/check", "tests/sv_004/fixtures/check"):
        path = Path(name)
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr("tools.gates.inventory.git_paths", lambda _, path=path: [path])
        for header, mode in (("#!/usr/bin/env python3\n", 0o644), ("# fixture\n", 0o755)):
            file.write_text(header + "# fixture\n" * 600)
            file.chmod(mode)
            with pytest.raises(ValueError, match="601 physical lines"):
                size_check(tmp_path, inventory(tmp_path))
    path = Path("src/mikrobi/sessions/core/cli")
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr("tools.gates.inventory.git_paths", lambda _: [path])
    with pytest.raises(ValueError, match=r"production Python entry points must use \.py"):
        inventory(tmp_path)


def test_task_tests_have_distinct_mypy_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    paths = []
    for task in ("sv_004", "sv_005"):
        directory = Path("tests") / task
        directory.mkdir(parents=True)
        test = directory / "test_smoke.py"
        test.write_text("def test_smoke() -> None:\n    assert True\n")
        paths.append(str(test))
    output, errors, status = api.run(["--config-file", str(CONFIG), "--no-site-packages", *paths])
    assert status == 0, output + errors


def test_task_tests_with_the_same_basename_collect(pytester: pytest.Pytester) -> None:
    for task in ("SV-004", "SV-005"):
        directory = pytester.path / "tests" / task
        directory.mkdir(parents=True)
        (directory / "test_smoke.py").write_text("def test_smoke() -> None:\n    assert True\n")
    result = pytester.runpytest_inprocess(
        "-c",
        str(CONFIG),
        "-p",
        "_hypothesis_pytestplugin",
        "-p",
        "pytest_asyncio.plugin",
        "--collect-only",
        "-q",
        "tests",
    )
    assert result.ret == pytest.ExitCode.OK
    for task in ("SV-004", "SV-005"):
        result.stdout.fnmatch_lines([f"*{task}/test_smoke.py::test_smoke"])


def test_component_edges_relative_imports_cycles_and_dynamic_imports(tmp_path: Path) -> None:
    left = Path("src/mikrobi/sessions/core/state.py")
    right = Path("src/mikrobi/sessions/resume/state.py")
    (tmp_path / left.parent).mkdir(parents=True)
    (tmp_path / right.parent).mkdir(parents=True)
    (tmp_path / left).write_text("from ..resume import state\n")
    (tmp_path / right).write_text("from ..core import state\n")
    a, b = "mikrobi.sessions.core", "mikrobi.sessions.resume"
    with pytest.raises(ValueError, match="forbidden import mikrobi.sessions.resume.state"):
        check_edges(tmp_path, [left, right], {a: [], b: []})
    with pytest.raises(ValueError, match="component import cycle"):
        check_edges(tmp_path, [left, right], {a: [b], b: [a]})
    (tmp_path / left).write_text('__import__("fixture")\n')
    with pytest.raises(ValueError, match="forbidden dynamic import"):
        check_edges(tmp_path, [left], {a: []})
    initializer = left.with_name("__init__.py")
    (tmp_path / initializer).write_text("from ..resume import state\n")
    (tmp_path / left).write_text("")
    with pytest.raises(ValueError, match="component import cycle"):
        check_edges(
            tmp_path,
            [left, right, initializer],
            {a: [], b: [a, f"{a}.__init__"], f"{a}.__init__": [b]},
        )


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("from asyncio.streams import open_connection\n", "asyncio.streams.open_connection"),
        ("import asyncio as event_loop\n", "asyncio"),
        ("from asyncio import create_subprocess_exec\n", "asyncio.create_subprocess_exec"),
        ("import os\nos.execv('fixture', ['fixture'])\n", "os"),
        ("import os\nos.spawnv(os.P_WAIT, 'fixture', ['fixture'])\n", "os"),
        ("from os import execv, spawnv\n", "os.execv"),
        ("import smtplib\nsmtplib.SMTP()\n", "smtplib"),
        ("import ftplib\nftplib.FTP()\n", "ftplib"),
        ("import runpy\nrunpy.run_module('fixture')\n", "runpy"),
        ("import subprocess\n", "subprocess"),
        ("import socket\n", "socket"),
        ("import http.client\n", "http.client"),
        ("from urllib import request\n", "urllib.request"),
        ("from importlib import import_module\n", "importlib.import_module"),
        ("import ctypes\n", "ctypes"),
        ("import multiprocessing\n", "multiprocessing"),
    ],
)
def test_component_cannot_grant_capability_imports(
    tmp_path: Path, source: str, target: str
) -> None:
    path = Path("src/mikrobi/sessions/core.py")
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_text(source)
    imports = {"mikrobi.sessions": [target]}
    with pytest.raises(ValueError, match=f"forbidden import {target} from"):
        check_edges(tmp_path, [path], imports)


def test_adapter_grants_are_exact_per_file_and_capability(tmp_path: Path) -> None:
    path = Path("src/mikrobi/adapters/v1/network.py")
    neighbor = path.with_name("neighbor.py")
    policy = load("pyproject.toml")["tool"]["mikrobi"]["quality"]
    grants = {path.as_posix(): ["asyncio.streams.open_connection"]}
    (tmp_path / path.parent).mkdir(parents=True)
    network = "from asyncio.streams import open_connection\n"
    (tmp_path / path).write_text(network + "from dataclasses import dataclass\n")
    check_edges(tmp_path, [path], policy["imports"], grants)
    for broad in ("asyncio", "asyncio.streams", "os"):
        with pytest.raises(ValueError, match="approved capability imports"):
            check_edges(tmp_path, [path], policy["imports"], {path.as_posix(): [broad]})
    (tmp_path / neighbor).write_text(network)
    with pytest.raises(ValueError, match=r"neighbor\.py:1: forbidden import"):
        check_edges(tmp_path, [path, neighbor], policy["imports"], grants)
    for capability in (
        "import asyncio",
        "import subprocess",
        "from os import spawnv",
        "import runpy",
    ):
        (tmp_path / path).write_text(network + capability + "\n")
        with pytest.raises(ValueError, match=r"network\.py:2: forbidden import"):
            check_edges(tmp_path, [path], policy["imports"], grants)


def test_task_group_loop_capabilities_require_exact_grants(tmp_path: Path) -> None:
    path = Path("src/mikrobi/sessions/core.py")
    (tmp_path / path.parent).mkdir(parents=True)
    imports = {"mikrobi.sessions": ["asyncio.TaskGroup", "asyncio.sleep"]}
    setup = """\
from asyncio import TaskGroup, sleep

async def probe() -> None:
    async with TaskGroup() as group:
        loop = group.create_task(sleep(0)).get_loop()
"""
    capabilities = """
        create_connection create_datagram_endpoint create_server create_unix_connection
        create_unix_server open_connection start_server subprocess_exec subprocess_shell
        sock_connect sock_sendto getaddrinfo connect_accepted_socket
    """.split()
    for capability in capabilities:
        for expression in (
            f"loop.{capability}()",
            f"getattr(loop, {capability!r})",
            f"loop.__getattribute__({capability!r})",
            f"object.__getattribute__(loop, {capability!r})",
        ):
            (tmp_path / path).write_text(setup + f"        {expression}\n")
            with pytest.raises(ValueError, match=f"forbidden loop capability {capability}"):
                check_edges(tmp_path, [path], imports)
            check_edges(tmp_path, [path], imports, {path.as_posix(): [f"asyncio.{capability}"]})
    (tmp_path / path).write_text(setup + "        loop.time()\n")
    check_edges(tmp_path, [path], imports)


def test_runtime_audit_rejects_events_from_unowned_production_frames() -> None:
    # Keep coverage attributed to this test while giving the audit hook a production filename.
    filename = ROOT / SMOKE.parent / "sessions" / Path(__file__).name
    probe = compile("emit(event, None, ('127.0.0.1', 0))", str(filename), "exec")
    for event in (
        "socket.connect",
        "subprocess.Popen",
        "os.exec",
        "os.spawnv",
        "os.posix_spawn",
        "os.system",
    ):
        with pytest.raises(NetworkBlocked, match=f"unowned production capability: {event}"):
            exec(probe, {"__file__": __file__, "emit": sys.audit, "event": event})


def test_external_network_is_blocked() -> None:
    remote = ("192.0.2.1", 48109)
    with socket.socket() as sock:
        with pytest.raises(PermissionError, match="numeric loopback"):
            sock.connect_ex(remote)
        with pytest.raises(PermissionError, match="numeric loopback"):
            sock.bind(remote)
        with pytest.raises(NetworkBlocked, match="numeric loopback"):
            sock.connect(remote)
        with pytest.raises(NetworkBlocked, match="numeric loopback"):
            sock.connect(("127.0.0.1%fixture.invalid", 48109))
    with socket.socket(type=socket.SOCK_DGRAM) as sock:
        with pytest.raises(PermissionError, match="numeric loopback"):
            sock.sendto(b"fixture", remote)
    with pytest.raises(PermissionError, match="numeric loopback"):
        socket.getaddrinfo("gate.invalid", 48109)
    for host in ("127.0.0.1%fixture.invalid", "::1%fixture", b"\xff", "127.1"):
        with pytest.raises(NetworkBlocked, match="numeric loopback"):
            socket.getaddrinfo(host, 48109, flags=socket.AI_NUMERICHOST)
    with pytest.raises(NetworkBlocked, match="reverse DNS"):
        socket.gethostbyaddr("127.0.0.1")
    with pytest.raises(PermissionError, match="native loading"):
        subprocess.run(["gate-command-that-must-not-launch"], check=True)


@pytest.mark.asyncio
async def test_async_external_connection_is_blocked() -> None:
    with pytest.raises(NetworkBlocked, match="numeric loopback"):
        await asyncio.open_connection("192.0.2.1", 48109)


def test_loopback_works() -> None:
    with socket.socket() as server, socket.socket() as client:
        for sock in (server, client):
            sock.settimeout(1)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        client.connect(server.getsockname())
        with server.accept()[0] as peer:
            assert peer.getpeername()[0] == "127.0.0.1"


def test_collection_guard_fixture_runs_before_test_functions() -> None:
    assert COLLECTION_DENIED


try:
    socket.getaddrinfo("collection-gate.invalid", 48109)
except NetworkBlocked:
    COLLECTION_DENIED = True
else:
    raise RuntimeError("collection networking was not blocked")


def test_notice_location_and_contents(tmp_path: Path) -> None:
    info = tmp_path / "synthetic-1.0.dist-info"
    nested = tmp_path / "synthetic/include"
    nested.mkdir(parents=True)
    (info / "licenses").mkdir(parents=True)
    (info / "METADATA").write_text("Name: synthetic\nVersion: 1.0\n")
    (nested / "LICENSE").write_text("approved fixture notice")
    record = info / "RECORD"
    record.write_text("synthetic-1.0.dist-info/METADATA,,\nsynthetic/include/LICENSE,,\n")
    wheel = PathDistribution(info)
    expected = {"licenses/LICENSE": [digest(b"approved fixture notice")]}
    with pytest.raises(ValueError, match="no applicable installed notice"):
        validate_notice_files("synthetic", wheel, {"mac:licenses/LICENSE": []}, "linux")
    with pytest.raises(ValueError, match="missing installed notice"):
        validate_notice_files("synthetic", wheel, expected)
    (info / "licenses/LICENSE").write_text("")
    with record.open("a") as out:
        out.write("synthetic-1.0.dist-info/licenses/LICENSE,,\n")
    with pytest.raises(ValueError, match="notice digest mismatch"):
        validate_notice_files("synthetic", wheel, expected)
    (info / "licenses/LICENSE").write_text("approved fixture notice")
    validate_notice_files(
        "synthetic", wheel, {"linux:licenses/LICENSE": next(iter(expected.values()))}, "linux"
    )


def test_workflow_action_approval(tmp_path: Path) -> None:
    path = tmp_path / "synthetic.yml"
    sha = "a" * 40
    approval = {"revision": sha, "license": "MIT"}
    policy = {"actions": {"synthetic/approved": approval}}
    valid = f'jobs: {{synthetic: {{"uses": synthetic/approved@{sha}}}}}\n'
    path.write_text(valid)
    with pytest.raises(ValueError, match="missing notice"):
        validate_actions(policy, [path])
    approval["notice"] = " "
    with pytest.raises(ValueError, match="missing notice"):
        validate_actions(policy, [path])
    approval["notice"] = "LICENSE"
    validate_actions(policy, [path])
    for bad in (
        "{uses: synthetic/unapproved@main}",
        '{"uses": "synthetic/unapproved@main"}',
        f"{{uses: synthetic/unapproved@{sha}, uses: synthetic/approved@{sha}}}",
        f"{{uses: synthetic/unapproved@{sha}}}",
    ):
        path.write_text(valid + f"steps: [{bad}]\n")
        with pytest.raises(ValueError, match="unapproved workflow action"):
            validate_actions(policy, [path])
    path.write_text("jobs: {uses: synthetic/approved@main}\n")
    policy["actions"]["synthetic/approved"]["revision"] = "main"
    with pytest.raises(ValueError, match="missing full SHA"):
        validate_actions(policy, [path])
