"""What may enter the image, and the notices that the wheels leave out."""

import io
import re
import tarfile
from importlib.metadata import Distribution
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from addon.build import context
from addon.build.smoke import check_notices, check_wheel_notices, stray_files, unowned_files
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


def link_parent(root: Path, name: str) -> None:
    """Move the directory of `name` out of the repository and leave a link in its place."""
    outside = root.with_name(f"{root.name}-outside")
    (root / name).parent.rename(outside)
    (root / name).parent.symlink_to(outside)


@pytest.mark.parametrize("name", ["linked.py", "runtime/service.py", "../service.py", "absent.py"])
def test_build_context_reads_only_regular_files_inside(tmp_path: Path, name: str) -> None:
    root = tmp_path / "repository"
    (root / "runtime").mkdir(parents=True)
    (tmp_path / "service.py").write_text("outside")
    (root / "linked.py").symlink_to(tmp_path / "service.py")
    (root / "runtime/service.py").write_text("inside")
    context.write(root, ["runtime/service.py"], io.BytesIO())
    link_parent(root, "runtime/service.py")
    with pytest.raises(ValueError, match="reached without links"):
        context.write(root, [name], io.BytesIO())


def test_build_uses_only_that_context() -> None:
    script = (ROOT / "addon/build/build.sh").read_text().replace("\\\n", " ")
    builds = [line.split() for line in script.splitlines() if "docker build" in line]
    assert len(builds) == 1
    assert builds[0][:4] == ["python3.12", "-E", "-s", "-m"]
    assert builds[0][4:6] == ["addon.build.context", "|"]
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
    notice = packages["protobuf"]["bundled"]["utf8_range"]["notice"]
    validate_bundled(packages, {notice})


NOTICE = "synthetic notice"
RECORD = {
    "license": "MIT",
    "notice": f"{NOTICE_DIRECTORY}/part.txt",
    "sha256": digest(NOTICE.encode()),
}


def check_record(root: Path, change: dict[str, str]) -> None:
    (root / NOTICE_DIRECTORY).mkdir(parents=True, exist_ok=True)
    (root / NOTICE_DIRECTORY / "part.txt").write_text(NOTICE)
    record = RECORD | change
    validate_bundled({"fixture": {"bundled": {"part": record}}}, {record["notice"]}, root)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"license": ""}, "invalid license"),
        ({"license": "MIT OR"}, "invalid license"),
        ({"license": "MPL-2.0"}, "needs owner approval"),
        ({"license": "MIT AND MPL-2.0"}, "needs owner approval"),
        ({"notice": f"{NOTICE_DIRECTORY}/absent.txt"}, "reached without links"),
        ({"notice": f"{NOTICE_DIRECTORY}/linked.txt"}, "reached without links"),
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


def test_notice_behind_a_linked_directory_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    check_record(root, {})
    link_parent(root, RECORD["notice"])
    with pytest.raises(ValueError, match="reached without links"):
        check_record(root, {})


@pytest.mark.parametrize("shipped", [set(), {RECORD["notice"], f"{NOTICE_DIRECTORY}/extra.txt"}])
def test_recorded_notices_are_exactly_the_shipped_ones(tmp_path: Path, shipped: set[str]) -> None:
    """An untracked notice does not reach the image, and an unrecorded one must not."""
    check_record(tmp_path, {})
    with pytest.raises(ValueError, match="tracked and recorded notices differ"):
        validate_bundled({"fixture": {"bundled": {"part": RECORD}}}, shipped, tmp_path)


def test_image_must_hold_every_recorded_notice(tmp_path: Path) -> None:
    approvals = {"fixture": {"bundled": {"part": RECORD}}}
    (tmp_path / "part.txt").write_text(NOTICE)
    assert check_notices(tmp_path, approvals) == 1
    (tmp_path / "extra.txt").write_text(NOTICE)
    with pytest.raises(SystemExit, match="bundled notices"):
        check_notices(tmp_path, approvals)
    (tmp_path / "extra.txt").unlink()
    (tmp_path / "part.txt").write_text("changed")
    with pytest.raises(SystemExit, match="bundled notices"):
        check_notices(tmp_path, approvals)


def test_image_must_hold_every_approved_wheel_notice(tmp_path: Path) -> None:
    folder = tmp_path / "fixture-1.dist-info"
    folder.mkdir()
    (folder / "METADATA").write_text("Metadata-Version: 2.1\nName: Fixture_Part\nVersion: 1\n")
    (folder / "LICENSE").write_text(NOTICE)
    (tmp_path / "Third.txt").write_text(NOTICE)
    (folder / "RECORD").write_text(
        "fixture-1.dist-info/METADATA,,\nfixture-1.dist-info/LICENSE,,\nThird.txt,,\n"
    )
    digests = [RECORD["sha256"]]
    notices = {"LICENSE": digests, "linux:Third.txt": digests, "mac:Other.txt": digests}
    approvals = {"fixture-part": {"notices": notices}}
    wheels = [Distribution.at(folder)]
    assert check_wheel_notices(wheels, approvals) == 2
    with pytest.raises(SystemExit, match="without approval"):
        check_wheel_notices(wheels, {})
    with pytest.raises(SystemExit, match="no notice for Linux"):
        check_wheel_notices(wheels, {"fixture-part": {"notices": {"mac:Other.txt": digests}}})
    # RECORD still lists the files.
    for notice in (tmp_path / "Third.txt", folder / "LICENSE"):
        notice.write_text("changed")
        with pytest.raises(SystemExit, match="missing or changed notice"):
            check_wheel_notices(wheels, approvals)
        notice.unlink()
        with pytest.raises(SystemExit, match="missing or changed notice"):
            check_wheel_notices(wheels, approvals)
        notice.write_text(NOTICE)


def test_a_package_without_metadata_is_found(tmp_path: Path) -> None:
    folder = tmp_path / "part-1.dist-info"
    folder.mkdir()
    for name, text in (("part.py", ""), ("_virtualenv.py", ""), ("part-1.dist-info/METADATA", "")):
        (tmp_path / name).write_text(text)
    (folder / "RECORD").write_text(
        "part.py,,\npart-1.dist-info/METADATA,,\npart-1.dist-info/RECORD,,\n"
    )
    assert unowned_files(tmp_path) == []
    for file in folder.iterdir():
        file.unlink()
    folder.rmdir()
    assert unowned_files(tmp_path) == [(tmp_path / "part.py").resolve()]


def test_hosted_image_job_builds_and_publishes_nothing() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["image"]
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow[True]["push"] == {"branches": ["main", "gate/**"]}
    assert set(workflow["jobs"]) == {"server", "interop", "image"}
    for each in workflow["jobs"].values():
        assert not {"if", "continue-on-error", "permissions"} & set(each)
        assert not any({"if", "continue-on-error"} & set(step) for step in each["steps"])
    assert "permissions" not in job
    assert job["runs-on"] == "ubuntu-24.04-arm"
    assert job["timeout-minutes"] <= 20
    checkout, python, *builds = job["steps"]
    assert [checkout, python] == workflow["jobs"]["server"]["steps"][:2]
    assert checkout["with"] == {"persist-credentials": False}
    scripts = ["addon/build/build.sh", "addon/supervisor/check.sh"]
    assert [build["run"] for build in builds] == scripts
    assert not any("docker push" in (ROOT / script).read_text() for script in scripts)


def test_hosted_jobs_cover_the_whole_gate() -> None:
    """Hosted CI splits the gate. The two modes leave nothing out, and both jobs always run."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    ran = {
        name: [
            mode
            for step in job["steps"]
            for mode in re.findall(r"tools/ci\.sh ?(\S*)", step.get("run", ""))
        ]
        for name, job in jobs.items()
    }
    assert ran == {"server": ["--server"], "interop": ["--interop"], "image": []}
    assert jobs["interop"]["timeout-minutes"] <= 10
    base = (ROOT / "addon/build/Dockerfile").read_text().split("FROM ")[1].split()[0]
    assert any(base in step.get("run", "") for step in jobs["interop"]["steps"])
    script = (ROOT / "tools/ci.sh").read_text()
    for mode, stage in (("server", "run_tests"), ("interop", "tests.integration.interop")):
        assert re.search(
            rf'== full \|\| "\$scope" == {mode} \]\]; then\n[^\n]*(\n[^\n]*)?{stage}', script
        )
