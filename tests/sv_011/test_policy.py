"""The codec needs one library. It has no general loader or process access."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.network import NetworkBlocked, audit, opus_library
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
        audit("ctypes.dlopen", (target,), network=set(), process=set(), opus=name)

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
