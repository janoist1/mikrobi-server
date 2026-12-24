"""The interoperability stage: python -m tests.integration.interop

It builds the pinned robot and runs the check_*.py files against it, the vectors of both
languages included. Without a passed test of every file there is no evidence. The other gates cannot collect these files, because their pytest may not start
a process. This one may, and every connection of it stays on loopback: an audit hook watches this
process and the server, and the robot accepts no other address without a flag.

The result goes to build/gate-evidence/interop.json, with the identity of both builds.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

from tests.integration.interop.firmware import ROOT, Build, Mismatch, prepare
from tests.integration.interop.scripted import loopback_only
from tools.gates.test_policy import TestPolicy

HERE = Path(__file__).parent
EVIDENCE = ROOT / "build/gate-evidence/interop.json"
DIALOGUE = (  # PR-023, PR-030 and SV-051. Their other tests start no process and run with all the others.
    "tests/evidence/w1-dialogue/check_conversation.py",
    "tests/evidence/w1-dialogue/check_talk.py",
    "tests/pr_030/check_home.py",
    "tests/sv_051/check_addon.py",
)
PYTHON_VECTORS = (
    "tests/pr_005/test_vectors.py",
    "tests/pr_016/test_effects.py",
    "tests/pr_016/test_jobs.py",
    "tests/pr_016/test_release.py",
    "tests/sv_019/test_control.py",
    "tests/sv_019/test_negotiation.py",
    "tests/sv_020/test_vectors.py",
    "tests/sv_021/test_vectors.py",
)


class Robot:
    """Every check gets the same build."""

    def __init__(self, build: Build) -> None:
        self.build = build

    @pytest.fixture(scope="session")
    def sim(self) -> Build:
        return self.build


def isolate() -> None:
    """PYTEST_ADDOPTS or PYTEST_PLUGINS of the caller could take checks out of the stage."""
    for name in [name for name in os.environ if name.startswith("PYTEST")]:
        del os.environ[name]
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"


def absent(passed: list[str]) -> list[str]:
    """The files of the stage of which no test has passed."""
    checks = [path.relative_to(ROOT).as_posix() for path in sorted(HERE.glob("check_*.py"))]
    ran = {test.partition("::")[0] for test in passed}
    return [name for name in (*checks, *DIALOGUE, *PYTHON_VECTORS) if name not in ran]


def run(build: Build, chosen: list[str]) -> int:
    isolate()
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="interop-", dir=ROOT / "build") as name:
        outcome = Path(name) / "tests.json"
        status = pytest.main(
            [
                "-q",
                f"-c{ROOT / 'pyproject.toml'}",
                f"-ocache_dir={Path(name) / 'cache'}",
                "-opython_files=test_*.py check_*.py",
                "-p_hypothesis_pytestplugin",
                "-ppytest_asyncio.plugin",
                "--durations=5",
                *(chosen or [str(HERE.relative_to(ROOT)), *DIALOGUE, *PYTHON_VECTORS]),
            ],
            plugins=[TestPolicy(outcome, whole=False), Robot(build)],
        )
        if status == 0 and not chosen:
            passed = json.loads(outcome.read_text())["passed"]
            if missing := absent(passed):
                raise Mismatch(f"no test has passed in {', '.join(missing)}")
            record = build.identity | {"passed": len(passed)}
            EVIDENCE.write_text(json.dumps(record, indent=2) + "\n")
    return int(status)


def main(chosen: list[str]) -> int:
    EVIDENCE.unlink(missing_ok=True)
    os.chdir(ROOT)
    build = prepare()
    print(json.dumps(build.identity, indent=2), flush=True)
    sys.addaudithook(loopback_only)
    return run(build, chosen)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Mismatch as error:
        sys.exit(f"Interoperability: {error}")
