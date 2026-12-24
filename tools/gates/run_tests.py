"""Run pytest in isolated children and require complete outputs from this invocation."""

import json
import os
import ssl
import subprocess
import sys
import tempfile
import tomllib
import warnings
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from typing import TypedDict

from tools.gates.coverage_budget import evaluate
from tools.gates.inventory import ROOT
from tools.gates.network import install
from tools.gates.test_policy import MIN_EXAMPLES, REQUIRED_PROPERTIES, REQUIRED_TESTS, TestPolicy

CONFIG = ROOT / "pyproject.toml"
SAFE_ENV = {"PATH", "LC_ALL", "LANG", "TERM", "TMPDIR", "TZ"}
CHILD_SECONDS = 180
# The whole partition. Each group is one child and the groups run at the same time, so list a folder
# only if no test in it depends on real time. Every other folder gets a child of its own, which runs
# after the groups with nothing beside it. Pytest runs a group in this order, so a folder that calls
# asyncio.run() stands before those with async tests, or it keeps their loop as sv_004 does.
GROUPS = (
    ("tests/pr_005",),
    ("tests/sv_005", "tests/sv_006", "tests/sv_011", "tests/sv_061", "tests/sv_016"),
    (
        "tests/pr_001",
        "tests/pr_002",
        "tests/pr_016",
        "tests/pr_028",
        "tests/sv_001",
        "tests/sv_003",
        "tests/sv_004",
        "tests/sv_019",
        "tests/sv_022",
        "tests/sv_023",
        "tests/test_gate_policy.py",
        "tests/test_gate_smoke.py",
    ),
    ("tests/sv_017", "tests/sv_021"),
)


class Outcome(TypedDict):
    collected: list[str]
    passed: list[str]
    examples: dict[str, int]


def clean_env(env: dict[str, str]) -> dict[str, str]:
    return {
        **{key: value for key, value in env.items() if key in SAFE_ENV},
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONNOUSERSITE": "1",
    }


def prepare_loopback_tls(run: Path) -> None:
    """Generate an ephemeral identity in the parent. The pytest process cannot spawn."""
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1,DNS:localhost",
            "-keyout",
            "loopback.key",
            "-out",
            "loopback.crt",
        ],
        cwd=run,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=15,
    )


def run_pytest(run: Path, grants: dict[str, list[str]], paths: Sequence[str]) -> int:
    """Run the tests under `paths`, or collect the whole suite if there are none."""
    install(grants)
    import pytest

    class Child:
        @pytest.fixture(scope="session")
        def loopback_tls(self) -> tuple[ssl.SSLContext, ssl.SSLContext]:
            client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client.load_verify_locations(run.parent / "loopback.crt")
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(run.parent / "loopback.crt", run.parent / "loopback.key")
            return client, server

        @pytest.fixture(scope="session")
        def loopback_files(self) -> tuple[Path, Path]:
            """The certificate, which is its own authority, and its key."""
            return run.parent / "loopback.crt", run.parent / "loopback.key"

        def pytest_collection(self) -> None:
            import_module("mikrobi")  # Coverage refuses a run that never imports the package.

        def pytest_runtest_logstart(self, nodeid: str) -> None:
            (run / "started").write_text(nodeid)

    measured = [
        "--cov=mikrobi",
        "--cov-branch",
        f"--cov-config={CONFIG}",
        "--cov-report=",  # The parent reports on the combined data.
    ]
    return pytest.main(
        [
            "-q",
            f"-c{CONFIG}",
            f"-ocache_dir={run / 'cache'}",
            "-ppytest_cov.plugin",
            "-p_hypothesis_pytestplugin",
            "-ppytest_asyncio.plugin",
            *([*measured, *paths] if paths else ["--collect-only", "tests"]),
        ],
        plugins=[TestPolicy(run / "tests.json", whole=not paths), Child()],
    )


def run_child(run: Path, name: str, paths: Sequence[str] = ()) -> bool:
    """Run one child to its end or its limit. Print the output of pytest unless it succeeds."""
    child = run / name
    child.mkdir()
    output = child / "output.txt"
    with output.open("wb") as out:
        try:
            status = subprocess.run(
                [sys.executable, "-m", "tools.gates.run_tests", "--child", str(child), *paths],
                env={**clean_env(dict(os.environ)), "COVERAGE_FILE": str(child / ".coverage")},
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=CHILD_SECONDS,
                cwd=ROOT,
            ).returncode
            result = f"exit {status}"
            if status == 0 and paths:
                require_reports(child)
        except ValueError as error:
            status, result = 1, str(error)
        except subprocess.TimeoutExpired:
            status, result = 1, f"no result after {CHILD_SECONDS} seconds"
    text = output.read_text(errors="replace").rstrip()
    label = f"{name} ({' '.join(paths) or 'full collection'})"
    if status == 0:
        print(f"PASS {label}: {text.rpartition(chr(10))[2]}", flush=True)
        return True
    started = child / "started"
    last = started.read_text() if started.is_file() else "none"
    print(f"{text}\nFAIL {label}: {result}, last started test: {last}\n", end="", flush=True)
    return False


def partition(tests: Sequence[str]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Split the top-level folders and files of the collected tests into groups and loners."""
    found = {"/".join(test.partition("::")[0].split("/")[:2]) for test in tests}
    listed = [entry for group in GROUPS for entry in group]
    if len(set(listed)) != len(listed) or not all(GROUPS):
        raise ValueError("test groups must be disjoint and must not be empty")
    if stale := set(listed) - found:
        raise ValueError(f"test groups list folders without tests: {sorted(stale)}")
    groups = {f"group-{number}": list(group) for number, group in enumerate(GROUPS, 1)}
    alone = enumerate(sorted(found - set(listed)), 1)
    return groups, {f"alone-{number}": [entry] for number, entry in alone}


def require_reports(child: Path) -> tuple[Path, Path]:
    reports = child / ".coverage", child / "tests.json"
    if any(path.is_symlink() or not path.is_file() or path.stat().st_size == 0 for path in reports):
        raise ValueError("current test invocation did not produce both reports")
    return reports


def merge_outcomes(tests: Sequence[str], children: dict[str, Outcome]) -> dict[str, int]:
    """Require that the children together ran exactly the full collection, each test once."""
    for name, child in children.items():
        if not child["collected"]:
            raise ValueError(f"{name}: collected no tests")
    collected = Counter(test for child in children.values() for test in child["collected"])
    passed = Counter(test for child in children.values() for test in child["passed"])
    examples = {test: n for child in children.values() for test, n in child["examples"].items()}
    if repeated := sorted(test for test, count in collected.items() if count > 1):
        raise ValueError(f"tests in more than one child: {repeated}")
    if difference := sorted(collected.keys() ^ set(tests)):
        raise ValueError(f"children differ from the full collection: {difference}")
    if passed != collected:
        raise ValueError(f"tests did not pass: {sorted(collected.keys() ^ passed.keys())}")
    if missing := sorted(
        (REQUIRED_TESTS - passed.keys()) | (REQUIRED_PROPERTIES - examples.keys())
    ):
        raise ValueError(f"missing required tests: {missing}")
    return {
        "collected": len(collected),
        "passed": len(passed),
        "minimum_examples": min(examples.values()),
        "properties": len(examples),
    }


def combine_coverage(run: Path, data: Sequence[Path]) -> Path:
    """Report on the data of all children. A warning is an error here as it is in pytest."""
    from coverage import Coverage

    report = run / "coverage.json"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        coverage = Coverage(data_file=str(run / ".coverage"), config_file=str(CONFIG))
        coverage.combine([str(path) for path in data], strict=True, keep=True)
        coverage.json_report(outfile=str(report))
    return report


def run_suite(run: Path) -> tuple[Path, dict[str, int]]:
    """Return the combined coverage report and the reconciled counts of the whole suite."""
    prepare_loopback_tls(run)
    if not run_child(run, "collection"):
        raise ValueError("the full collection failed")
    tests = json.loads((run / "collection/tests.json").read_text())["collected"]
    groups, alone = partition(tests)
    with ThreadPoolExecutor(len(groups)) as pool:
        results = list(pool.map(lambda name: run_child(run, name, groups[name]), groups))
    results += [run_child(run, name, paths) for name, paths in alone.items()]
    names = [*groups, *alone]
    if failed := [name for name, passed in zip(names, results, strict=True) if not passed]:
        raise ValueError(f"failed children: {', '.join(failed)}")
    reports = {name: require_reports(run / name) for name in names}
    outcomes = {name: json.loads(outcome.read_text()) for name, (_, outcome) in reports.items()}
    counts = merge_outcomes(tests, outcomes)
    return combine_coverage(run, [data for data, _ in reports.values()]), counts


def validate_test_counts(outcomes: object) -> None:
    if (
        not isinstance(outcomes, dict)
        or outcomes.keys() != {"collected", "passed", "minimum_examples", "properties"}
        or any(type(count) is not int or count <= 0 for count in outcomes.values())
        or outcomes["collected"] != outcomes["passed"]
        or outcomes["passed"] < len(REQUIRED_TESTS)
        or not len(REQUIRED_PROPERTIES) <= outcomes["properties"] <= outcomes["passed"]
        or outcomes["minimum_examples"] < MIN_EXAMPLES
    ):
        raise ValueError("invalid test evidence counts")


def main() -> int:
    tools = tomllib.loads(CONFIG.read_text())["tool"]
    if tools["coverage"]["report"] != {"exclude_lines": [], "partial_branches": []}:
        raise ValueError("coverage exclusion configuration must remain empty")
    if len(sys.argv) >= 3 and sys.argv[1] == "--child":
        grants = tools["mikrobi"]["quality"]["adapter_imports"]
        return run_pytest(Path(sys.argv[2]), grants, sys.argv[3:])
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="coverage-", dir=build) as temp:
        coverage, outcomes = run_suite(Path(temp))
        validate_test_counts(outcomes)
        measured = evaluate(coverage, tools["mikrobi"]["quality"]["coverage"])
    evidence = build / "gate-evidence"
    evidence.mkdir(exist_ok=True)
    (evidence / "server.json").write_text(
        json.dumps({"coverage": measured, "tests": outcomes}, indent=2) + "\n"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Test and coverage gate: {error}")
