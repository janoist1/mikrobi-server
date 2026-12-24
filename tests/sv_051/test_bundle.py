"""The folder that the Supervisor builds: one Dockerfile, only our files, no Speech SDK by itself."""

import io
import re
import tarfile

import pytest

from addon.build import context
from addon.supervisor import bundle
from tools.gates.inventory import ROOT

# What git would list. The tests may not start it, check_addon.py does.
NAMES = [
    path.relative_to(ROOT).as_posix()
    for spec in (*context.PATHSPECS, *bundle.TOP, *bundle.CODE)
    for path in sorted(ROOT.glob(spec.removeprefix(":(glob)")))
]


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names = list(NAMES)
    monkeypatch.setattr(context, "tracked", lambda root, pathspecs: list(names))
    return names


def unpacked(*, speech: bool) -> dict[str, bytes]:
    output = io.BytesIO()
    bundle.write(ROOT, output, speech=speech)
    output.seek(0)
    with tarfile.open(fileobj=output) as archive:
        members = {entry.name: archive.extractfile(entry) for entry in archive}
    return {name: file.read() for name, file in members.items() if file}


def test_the_folder_has_what_the_supervisor_wants(listed: list[str]) -> None:
    files = unpacked(speech=False)
    assert {"config.yaml", "Dockerfile", "translations/hu.yaml", "uv.lock"} <= files.keys()
    assert files["config.yaml"] == (ROOT / "addon/supervisor/config.yaml").read_bytes()
    assert not any(name.startswith(("tests/", "docs/evidence")) for name in files)
    # The Supervisor looks for a manifest in every folder below.
    assert [name for name in files if "config." in name and not name.endswith(".py")] == [
        "config.yaml"
    ]


@pytest.mark.parametrize("speech", [True, False])
def test_the_sdk_is_in_the_image_only_on_request(speech: bool, listed: list[str]) -> None:
    """docs/provenance/README.md: it may be in no image that is given to anybody."""
    text = unpacked(speech=speech)["Dockerfile"].decode().replace("\\\n", " ")
    assert re.findall(r"^ARG (.*)$", text, re.M) == [f"SPEECH={'yes' if speech else 'no'}"]
    extras = [line for line in text.splitlines() if "extra" in line and not line.startswith("#")]
    assert len(extras) == 1 and extras[0].startswith('RUN if [ "$SPEECH" = yes ]; then')
    for name in ("addon/supervisor/check.sh", ".github/workflows/ci.yml"):
        script = (ROOT / name).read_text()
        assert "--speech" not in script and "SPEECH=" not in script
        assert not re.search(r"docker (push|login|save)|--push", script)


def test_every_stage_that_is_named_exists(listed: list[str]) -> None:
    text = unpacked(speech=False)["Dockerfile"].decode()
    stages = re.findall(r"^FROM \S+ AS (\w+)$", text, re.M)
    assert stages == ["build", "runtime", "addon"]
    assert set(re.findall(r"--from=(\w+)", text)) <= set(stages)
    outside = {name for name in re.findall(r"^FROM (\S+)", text, re.M) if name not in stages}
    assert len(outside) == 1 and "@sha256:" in outside.pop()


def test_an_untracked_manifest_stops_it(listed: list[str]) -> None:
    listed.remove("addon/supervisor/config.yaml")
    with pytest.raises(ValueError, match="config.yaml"):
        unpacked(speech=False)
