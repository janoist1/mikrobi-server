"""The catalog entries added for the runtime stay exact, and only health can listen."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.source import check_edges

QUALITY = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mikrobi"]["quality"]
RULES: dict[str, list[str]] = QUALITY["imports"]
GRANTS: dict[str, list[str]] = QUALITY["adapter_imports"]
RUNTIME = Path("src/mikrobi/runtime")
RUNTIME_GRANTS = {
    path: names for path, names in GRANTS.items() if Path(path).is_relative_to(RUNTIME)
}


def check(tmp_path: Path, name: str, source: str, rules: dict[str, list[str]]) -> None:
    path = RUNTIME / name
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text(source)
    check_edges(tmp_path, [path], rules)


@pytest.mark.parametrize(
    "member",
    ["signal.signal", "faulthandler.dump_traceback_later", "sys.argv"],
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


def check_runtime(tmp_path: Path, name: str, line: str) -> None:
    """Check the real runtime sources with one added import, under the real rules and grants."""
    paths = [path.relative_to(ROOT) for path in (ROOT / RUNTIME).glob("*.py")]
    paths.append(Path("src/mikrobi/__init__.py"))
    for path in paths:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        added = f"\n{line}\n" if path == RUNTIME / name else ""
        (tmp_path / path).write_text((ROOT / path).read_text() + added)
    check_edges(tmp_path, paths, RULES, RUNTIME_GRANTS)


def test_process_state_is_granted_to_one_file_each() -> None:
    assert RUNTIME_GRANTS == {
        "src/mikrobi/runtime/diagnostics.py": [
            "logging",
            "os.O_WRONLY",
            "os.close",
            "os.dup",
            "os.dup2",
            "os.open",
            "os.write",
            "sys",
            "threading",
        ],
    }


@pytest.mark.parametrize("target", [target for entries in GRANTS.values() for target in entries])
def test_a_component_cannot_declare_process_state(tmp_path: Path, target: str) -> None:
    module, _, member = target.rpartition(".")
    source = f"from {module} import {member}\n" if module else f"import {target}\n"
    with pytest.raises(ValueError, match=f"forbidden import {target}"):
        check(tmp_path, "service.py", source, RULES | {"mikrobi.runtime": [target]})


@pytest.mark.parametrize("line", ["from os import O_WRONLY, open as descriptor", "import sys as s"])
def test_the_owning_file_can_import_its_capability(tmp_path: Path, line: str) -> None:
    check_runtime(tmp_path, "diagnostics.py", line)


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("service.py", "from os import open, write, O_WRONLY"),
        ("service.py", "from os import write as emit"),
        ("service.py", "from os import *"),
        ("service.py", "import os"),
        ("service.py", "import os.path"),
        ("service.py", "import logging as log"),
        ("service.py", "def late():\n    from os import write"),
        ("diagnostics.py", "from os import remove"),
        ("__main__.py", "from os import write"),
        # Taking the capability from its owner is the same import by another route.
        ("service.py", "from mikrobi.runtime.diagnostics import write"),
        ("service.py", "from .diagnostics import sys as state"),
        ("service.py", "from mikrobi.runtime.diagnostics import *"),
        ("__main__.py", "from mikrobi.runtime.diagnostics import open_descriptor"),
        # A module object exposes the capability as an attribute.
        ("service.py", "from . import diagnostics as d"),
        ("service.py", "from mikrobi.runtime import diagnostics"),
        ("service.py", "from mikrobi.runtime import *"),
        ("service.py", "from . import *"),
        ("service.py", "import mikrobi.runtime.diagnostics as d"),
        # Binds aiohttp, which includes the client.
        ("health.py", "import aiohttp.web"),
    ],
)
def test_every_import_form_needs_the_grant(tmp_path: Path, name: str, line: str) -> None:
    with pytest.raises(ValueError, match="forbidden import"):
        check_runtime(tmp_path, name, line)


@pytest.mark.parametrize(
    "line",
    [
        "from . import write",
        "from . import *",
        "from .__init__ import write",
        "from mikrobi.runtime import write",
        "from mikrobi.runtime import *",
        "from mikrobi.runtime.__init__ import write as emit",
        "from mikrobi import runtime",
        "import mikrobi.runtime as r",
        "import mikrobi.runtime.__init__ as r",
    ],
)
def test_a_grant_to_a_package_initializer_stays_there(tmp_path: Path, line: str) -> None:
    initializer, service = RUNTIME / "__init__.py", RUNTIME / "service.py"
    (tmp_path / RUNTIME).mkdir(parents=True)
    (tmp_path / initializer).write_text("from os import write\n")
    (tmp_path / service).write_text("")
    grants = {initializer.as_posix(): ["os.write"]}
    check_edges(tmp_path, [initializer, service], RULES, grants)
    (tmp_path / service).write_text(f"{line}\n")
    with pytest.raises(ValueError, match="forbidden import"):
        check_edges(tmp_path, [initializer, service], RULES, grants)


def test_a_dotted_import_needs_an_alias_also_with_a_grant(tmp_path: Path) -> None:
    path = RUNTIME / "service.py"
    grants = {path.as_posix(): ["asyncio.subprocess"]}
    (tmp_path / RUNTIME).mkdir(parents=True)
    for line in ("import asyncio.subprocess as processes", "from asyncio import subprocess"):
        (tmp_path / path).write_text(f"{line}\n")
        check_edges(tmp_path, [path], RULES, grants)
    (tmp_path / path).write_text("import asyncio.subprocess\n")
    with pytest.raises(ValueError, match="binds the whole package asyncio"):
        check_edges(tmp_path, [path], RULES, grants)
