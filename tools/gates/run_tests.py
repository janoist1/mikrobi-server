"""Run pytest with isolated configuration and require outputs from this invocation."""

import json
import os
import ssl
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from tools.gates.coverage_budget import evaluate
from tools.gates.inventory import ROOT
from tools.gates.network import install
from tools.gates.test_policy import MIN_EXAMPLES, REQUIRED_PROPERTIES, REQUIRED_TESTS, TestPolicy

CONFIG = ROOT / "pyproject.toml"
SAFE_ENV = {"PATH", "LC_ALL", "LANG", "TERM", "TMPDIR", "TZ"}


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
            "subjectAltName=IP:127.0.0.1",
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


def run_pytest(run: Path, grants: dict[str, list[str]]) -> int:
    install(grants)
    import pytest

    class TLS:
        @pytest.fixture(scope="session")
        def loopback_tls(self) -> tuple[ssl.SSLContext, ssl.SSLContext]:
            client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client.load_verify_locations(run / "loopback.crt")
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(run / "loopback.crt", run / "loopback.key")
            return client, server

    return pytest.main(
        [
            "-q",
            f"-c{CONFIG}",
            "tests",
            "-ppytest_cov.plugin",
            "-p_hypothesis_pytestplugin",
            "-ppytest_asyncio.plugin",
            "--cov=mikrobi",
            "--cov-branch",
            f"--cov-config={CONFIG}",
            f"--cov-report=json:{run / 'coverage.json'}",
        ],
        plugins=[TestPolicy(run / "tests.json"), TLS()],
    )


def require_reports(run: Path) -> tuple[Path, Path]:
    reports = run / "coverage.json", run / "tests.json"
    if any(path.is_symlink() or not path.is_file() or path.stat().st_size == 0 for path in reports):
        raise ValueError("current test invocation did not produce both reports")
    return reports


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
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        return run_pytest(Path(sys.argv[2]), tools["mikrobi"]["quality"]["adapter_imports"])
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="coverage-", dir=build) as temp:
        run = Path(temp)
        prepare_loopback_tls(run)
        env = {**clean_env(dict(os.environ)), "COVERAGE_FILE": str(run / ".coverage")}
        subprocess.run(
            [sys.executable, "-m", "tools.gates.run_tests", "--child", str(run)],
            env=env,
            check=True,
            timeout=180,
            cwd=ROOT,
        )
        coverage, tests = require_reports(run)
        outcomes = json.loads(tests.read_text())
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
