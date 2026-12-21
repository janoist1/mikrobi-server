"""The catalog entries added for the runtime stay exact, and only health can listen."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.source import check_edges

RULES: dict[str, list[str]] = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"][
    "mikrobi"
]["quality"]["imports"]


def check(tmp_path: Path, name: str, source: str, rules: dict[str, list[str]]) -> None:
    path = Path("src/mikrobi/runtime") / name
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text(source)
    check_edges(tmp_path, [path], rules)


@pytest.mark.parametrize(
    "member",
    [
        "signal.signal",
        "logging.basicConfig",
        "faulthandler.dump_traceback_later",
        "sys.argv",
        "os.write",
    ],
)
def test_runtime_members_pass_only_by_exact_name(tmp_path: Path, member: str) -> None:
    module, _, name = member.rpartition(".")
    check(tmp_path / "exact", "service.py", f"from {module} import {name}\n", RULES)
    for index, source in enumerate((f"import {module}\n", f"from {module} import other\n")):
        # Declaring the wider import does not help, because the catalog lacks it.
        wider = RULES | {"mikrobi.runtime": [module, f"{module}.other"]}
        with pytest.raises(ValueError, match="forbidden import"):
            check(tmp_path / str(index), "service.py", source, wider)


def test_only_the_health_component_can_import_the_web_server(tmp_path: Path) -> None:
    source = "from aiohttp import web\n"
    check(tmp_path / "health", "health.py", source, RULES)
    with pytest.raises(ValueError, match="forbidden import aiohttp.web"):
        check(tmp_path / "service", "service.py", source, RULES)
    # The source gate cannot see this route, so the module must not hold the name.
    with pytest.raises(ImportError):
        exec("from mikrobi.runtime.health import web")
