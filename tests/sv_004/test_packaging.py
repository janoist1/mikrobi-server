"""What may enter the image, and the notices that the wheels leave out."""

import io
import re
import tarfile
from pathlib import Path

import pytest

from addon.build import context
from addon.build.smoke import stray_files
from tools.gates.dependencies import NOTICE_DIRECTORY, digest, load, validate_bundled
from tools.gates.inventory import ROOT


def test_build_context_takes_tracked_files_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracked = ["src/mikrobi/runtime/service.py", "docs/provenance/notices/utf8_range.txt"]
    planted = ["src/mikrobi/runtime/.env.py", "docs/provenance/notices/.env.txt"]
    for name in tracked + planted:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    commands: list[list[str]] = []

    def git(command: list[str], *, cwd: Path) -> bytes:
        commands.append(command)
        assert cwd == tmp_path
        return "".join(f"{name}\0" for name in tracked).encode()

    monkeypatch.setattr("addon.build.context.subprocess.check_output", git)
    output = io.BytesIO()
    context.write(tmp_path, context.tracked(tmp_path), output)
    # --others would add untracked files. evidence/SV-004.md has the run against real git.
    assert commands == [["git", "ls-files", "-z", "--cached", "--", *context.PATHSPECS]]
    output.seek(0)
    with tarfile.open(fileobj=output) as archive:
        assert archive.getnames() == tracked
        assert {(entry.uid, entry.uname) for entry in archive} == {(0, "")}


def test_build_context_rejects_a_symlink(tmp_path: Path) -> None:
    (tmp_path / "linked.py").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="only regular files"):
        context.write(tmp_path, ["linked.py"], io.BytesIO())


def test_build_uses_only_that_context() -> None:
    script = (ROOT / "addon/build/build.sh").read_text().replace("\\\n", " ")
    builds = [line.split() for line in script.splitlines() if "docker build" in line]
    assert len(builds) == 1
    assert builds[0][:4] == ["python3.12", "-I", "addon/build/context.py", "|"]
    assert builds[0][-1] == "-"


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
    packages = load("docs/quality/dependencies.toml")["packages"]
    assert "utf8_range" in packages["protobuf"]["bundled"]
    validate_bundled(packages)


NOTICE = "synthetic notice"
RECORD = {
    "license": "MIT",
    "notice": f"{NOTICE_DIRECTORY}/part.txt",
    "sha256": digest(NOTICE.encode()),
}


def check_record(root: Path, change: dict[str, str]) -> None:
    (root / NOTICE_DIRECTORY).mkdir(parents=True, exist_ok=True)
    (root / NOTICE_DIRECTORY / "part.txt").write_text(NOTICE)
    validate_bundled({"fixture": {"bundled": {"part": RECORD | change}}}, root)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"license": ""}, "invalid license"),
        ({"license": "MIT OR"}, "invalid license"),
        ({"license": "MPL-2.0"}, "needs owner approval"),
        ({"license": "MIT AND MPL-2.0"}, "needs owner approval"),
        ({"notice": f"{NOTICE_DIRECTORY}/absent.txt"}, "no notice file"),
        ({"notice": f"{NOTICE_DIRECTORY}/linked.txt"}, "no notice file"),
        ({"notice": "README.md"}, "needs a .txt notice in"),
        ({"notice": f"{NOTICE_DIRECTORY}/../part.txt"}, "needs a .txt notice in"),
        ({"notice": f"{NOTICE_DIRECTORY}/empty.txt", "sha256": digest(b"")}, "empty or changed"),
        ({"sha256": "0" * 64}, "empty or changed"),
    ],
)
def test_bundled_code_needs_its_notice(
    tmp_path: Path, change: dict[str, str], message: str
) -> None:
    check_record(tmp_path, {})
    (tmp_path / "README.md").write_text(NOTICE)
    (tmp_path / NOTICE_DIRECTORY / "empty.txt").touch()
    (tmp_path / NOTICE_DIRECTORY / "linked.txt").symlink_to("part.txt")
    with pytest.raises(ValueError, match=message):
        check_record(tmp_path, change)


def test_notice_directory_holds_only_recorded_files(tmp_path: Path) -> None:
    check_record(tmp_path, {})
    (tmp_path / NOTICE_DIRECTORY / ".env.txt").write_text("planted")
    with pytest.raises(ValueError, match="without a bundled record"):
        check_record(tmp_path, {})
