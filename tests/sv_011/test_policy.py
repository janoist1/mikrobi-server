"""The codec needs one library. It has no general loader or process access."""

import hashlib
import sys
import tomllib
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from tools.gates import network
from tools.gates.inventory import ROOT
from tools.gates.network import NetworkBlocked, opus_library
from tools.gates.source import check_edges

OWNER = Path("src/mikrobi/media/codec/opus.py")
NEIGHBOR = OWNER.with_name("neighbor.py")


def test_binding_grant_is_file_scoped(tmp_path: Path) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mikrobi"]["quality"]
    grants = {str(OWNER): config["adapter_imports"][str(OWNER)]}
    rules = config["imports"]
    (tmp_path / OWNER.parent).mkdir(parents=True)
    (tmp_path / OWNER).write_text("from opuslib_next.api import decoder\n")
    check_edges(tmp_path, [OWNER], rules, grants)
    (tmp_path / NEIGHBOR).write_text("from opuslib_next.api import decoder\n")
    with pytest.raises(ValueError, match="adapter grants"):
        check_edges(tmp_path, [NEIGHBOR], rules, {str(NEIGHBOR): grants[str(OWNER)]})
    for source in (
        "from opuslib_next.api import libopus",
        "from opuslib_next.api import decoder",
        "import opuslib_next",
        "from ctypes import c_int16",
    ):
        (tmp_path / NEIGHBOR).write_text(source)
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [OWNER, NEIGHBOR], rules, grants)
    for source in ("import ctypes", "from ctypes import CDLL", "import opuslib_next"):
        (tmp_path / OWNER).write_text(source)
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [OWNER], rules, grants)


def test_native_load_is_file_and_library_scoped() -> None:
    name = opus_library()

    def emit(target: object) -> None:
        sys.audit("ctypes.dlopen", target)

    def probe(path: Path, target: object) -> None:
        code = compile("emit(target)", str(ROOT / path), "exec")
        exec(code, {"__file__": __file__, "emit": emit, "target": target})

    probe(OWNER, name)
    with pytest.raises(NetworkBlocked):
        emit(name)
    for path, target in (
        (NEIGHBOR, name),
        (OWNER, None),
        (OWNER, "libopus.so"),
        (OWNER, str(Path("elsewhere") / Path(name).name)),
        (OWNER, name + ".extra"),
    ):
        with pytest.raises(NetworkBlocked):
            probe(path, target)


def test_hosted_codec_uses_reviewed_build() -> None:
    ledger = tomllib.loads((ROOT / "docs/provenance/server.toml").read_text())["candidate"]
    approved = next(entry for entry in ledger if entry["id"] == "libopus")
    pins = tomllib.loads((ROOT / "docs/quality/dependencies.toml").read_text())["native"]["libopus"]
    assert approved["verified"] and approved["disposition"] == "use"
    assert pins["linux"]["version"] == approved["revision"]
    assert pins["linux"]["license"] == approved["license"]
    assert pins["linux"]["notice_sha256"] in approved["verification_step"]
    assert pins["darwin"]["license"] == "BSD-3-Clause"
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["server"]
    base = (ROOT / "addon/build/Dockerfile").read_text().split("FROM ")[1].split()[0]
    assert job["runs-on"] == "ubuntu-24.04-arm"
    (command,) = [step["run"] for step in job["steps"] if "tools/ci.sh" in step.get("run", "")]
    assert "docker run" in command and "--platform linux/arm64" in command
    package = f"libopus0={approved['revision']}"
    assert command.index(base) < command.index(package) < command.index("tools/ci.sh")


@pytest.mark.parametrize("changed", ["binary", "notice"])
def test_changed_installation_is_denied(monkeypatch: pytest.MonkeyPatch, changed: str) -> None:
    library = Path(opus_library()).resolve()
    original = Path.read_bytes

    def altered(path: Path) -> bytes:
        target = path == library if changed == "binary" else path.name in ("COPYING", "copyright")
        return b"changed" if target else original(path)

    monkeypatch.setattr(Path, "read_bytes", altered)
    with pytest.raises(ValueError, match="libopus"):
        opus_library()


def test_debian_opus_checks_the_installed_package(tmp_path: Path) -> None:
    db = tmp_path / "var/lib/dpkg"
    (db / "info").mkdir(parents=True)
    binary = tmp_path / "usr/lib/aarch64-linux-gnu/libopus.so.0.fixture"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"fixture")
    binary.with_name("libopus.so.0").symlink_to(binary.name)
    checksum = hashlib.md5(binary.read_bytes(), usedforsecurity=False).hexdigest()
    (db / "info/libopus0:arm64.md5sums").write_text(f"{checksum}  {binary.relative_to(tmp_path)}\n")
    record = (
        "Package: libopus0\nStatus: install ok installed\nArchitecture: arm64\nVersion: 1.5.2-2\n"
    )
    status = db / "status"
    for wrong in ("arm64", "1.5.2-2", "install ok installed", "libopus0"):
        status.write_text(record.replace(wrong, "other"))
        with pytest.raises(ValueError, match="libopus"):
            network.debian_opus(tmp_path, "1.5.2-2")
    status.write_text(record)
    assert network.debian_opus(tmp_path, "1.5.2-2") == binary
    binary.write_bytes(b"replacement")
    with pytest.raises(ValueError, match="libopus"):
        network.debian_opus(tmp_path, "1.5.2-2")
