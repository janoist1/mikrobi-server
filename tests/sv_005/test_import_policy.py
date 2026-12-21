"""The two hash functions that identity needs are exact catalog entries, not whole modules."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.source import check_edges

RULES: dict[str, list[str]] = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"][
    "mikrobi"
]["quality"]["imports"]


@pytest.mark.parametrize("member", ["hashlib.sha256", "hmac.compare_digest"])
def test_hash_members_pass_only_by_exact_name(tmp_path: Path, member: str) -> None:
    module, _, name = member.rpartition(".")
    path = Path("src/mikrobi/identity/probe.py")
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_text(f"from {module} import {name}\n")
    check_edges(tmp_path, [path], RULES)
    with pytest.raises(ValueError, match="forbidden import"):
        check_edges(tmp_path, [path], RULES | {"mikrobi.identity": []})
    for source in (f"import {module}\n", f"from {module} import new\n"):
        (tmp_path / path).write_text(source)
        # Declaring the wider import does not help, because the catalog lacks it.
        wider = RULES | {"mikrobi.identity": [module, f"{module}.new"]}
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [path], wider)
