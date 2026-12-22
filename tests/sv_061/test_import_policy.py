"""The disk writer alone gets the required filesystem capabilities."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.source import check_edges


def test_storage_capabilities_are_file_scoped(tmp_path: Path) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mikrobi"]["quality"]
    adapter = Path("src/mikrobi/identity_migration/file.py")
    neighbor = adapter.with_name("directory.py")
    (tmp_path / adapter.parent).mkdir(parents=True)
    (tmp_path / adapter).write_text("from os import replace, fsync\n")
    grants = {
        path: names
        for path, names in config["adapter_imports"].items()
        if Path(path).is_relative_to(adapter.parent)
    }
    assert grants == {
        str(adapter): """
        fcntl.LOCK_EX fcntl.LOCK_NB fcntl.flock os.O_CREAT os.O_DIRECTORY os.O_EXCL
        os.O_NOFOLLOW os.O_NONBLOCK os.O_RDONLY os.O_WRONLY os.close os.fstat os.fsync
        os.geteuid os.open os.replace os.unlink stat.S_ISREG
    """.split()
    }
    check_edges(tmp_path, [adapter], config["imports"], grants)
    for code in (
        "from os import replace",
        "from os import fsync",
        "from fcntl import flock",
        "import os",
    ):
        (tmp_path / neighbor).write_text(code)
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [adapter, neighbor], config["imports"], grants)
    (tmp_path / adapter).write_text("import os\n")
    with pytest.raises(ValueError, match="forbidden import"):
        check_edges(tmp_path, [adapter], config["imports"], grants)
