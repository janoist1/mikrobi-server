"""What may enter the image, and the notices that the wheels leave out."""

import re
from pathlib import Path
from typing import Any

import pytest

from addon.build.smoke import stray_files
from tools.gates.dependencies import load, validate_bundled
from tools.gates.inventory import PACKAGE, ROOT

UTF8_RANGE = {"license": "MIT", "notice": "notice.txt", "sha256": ""}


def test_build_context_names_every_package_directory_and_nothing_wider() -> None:
    lines = (ROOT / "addon/build/Dockerfile.dockerignore").read_text().splitlines()
    rules = [line for line in lines if line and not line.startswith("#")]
    assert rules[0] == "*"
    packages = {path.parent.relative_to(ROOT) for path in (ROOT / PACKAGE).rglob("*.py")}
    assert {rule for rule in rules[1:] if rule.startswith("!src")} == {
        f"!{package}/*.py" for package in packages
    }
    assert all(rule.startswith("!") and "**" not in rule for rule in rules[1:])


def test_build_script_acts_only_on_the_container_it_created() -> None:
    """A fixed name could belong to a parallel run, also when this run failed to create it."""
    lines = (ROOT / "addon/build/build.sh").read_text().splitlines()
    script = "\n".join(line for line in lines if not line.lstrip().startswith(("#", "printf")))
    assert "--name" not in script
    calls = re.findall(r"docker (start|logs|stop|rm|inspect|kill)\b(.*)", script)
    assert {command for command, _ in calls} == {"start", "logs", "stop", "rm", "inspect"}
    assert all('"$container"' in arguments for _, arguments in calls)
    assert script.count("container=") == 2  # Empty until docker create has succeeded.
    assert "container=$(docker create " in script


def test_every_file_that_is_not_python_is_stray(tmp_path: Path) -> None:
    (tmp_path / "runtime/__pycache__").mkdir(parents=True)
    for name in ("__init__.py", "runtime/service.py", "runtime/__pycache__/service.pyc"):
        (tmp_path / name).touch()
    assert stray_files(tmp_path) == []
    stray = {tmp_path / name for name in ("private", ".env", "runtime/notes.txt", "loose.pyc")}
    for path in stray:
        path.touch()
    link = tmp_path / "linked"
    link.symlink_to(tmp_path / "runtime")
    assert set(stray_files(tmp_path)) == {*stray, link}


def test_utf8_range_notice_is_recorded() -> None:
    protobuf = load("docs/quality/dependencies.toml")["packages"]["protobuf"]
    assert "utf8_range" in protobuf["bundled"]
    validate_bundled("protobuf", protobuf)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"notice": "absent.txt"}, "missing or changed notice"),
        ({"sha256": "0" * 64}, "missing or changed notice"),
        ({"license": "MPL-2.0"}, "needs owner approval"),
    ],
)
def test_bundled_code_needs_its_notice(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    (tmp_path / "notice.txt").write_text("synthetic notice")
    digest = "f33af4a79554ff84a5839533fd1cd25c39a17e849d6e9215fa3eeb9eb26f08ca"
    record = UTF8_RANGE | {"sha256": digest}
    validate_bundled("fixture", {"bundled": {"part": record}}, tmp_path)
    with pytest.raises(ValueError, match=message):
        validate_bundled("fixture", {"bundled": {"part": record | change}}, tmp_path)
