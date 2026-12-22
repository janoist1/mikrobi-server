"""The pool may look up its own task and own a thread pool, and nothing beyond that."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.source import check_edges


def test_only_declared_task_lookup_is_available(tmp_path: Path) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    rules = config["tool"]["mikrobi"]["quality"]["imports"]
    owner = "mikrobi.runtime_workers"
    path = Path("src/mikrobi/runtime_workers/pool.py")
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_text("from asyncio import current_task\n")
    check_edges(tmp_path, [path], rules)
    with pytest.raises(ValueError, match="forbidden import"):
        check_edges(tmp_path, [path], rules | {owner: []})
    wider = rules | {owner: ["asyncio", "asyncio.all_tasks"]}
    for source in ("import asyncio", "from asyncio import all_tasks"):
        (tmp_path / path).write_text(source + "\n")
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [path], wider)


def test_only_declared_thread_pool_is_available(tmp_path: Path) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    rules = config["tool"]["mikrobi"]["quality"]["imports"]
    owner = "mikrobi.runtime_workers"
    path = Path("src/mikrobi/runtime_workers/pool.py")
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_text("from concurrent.futures import ThreadPoolExecutor\n")
    check_edges(tmp_path, [path], rules)
    with pytest.raises(ValueError, match="forbidden import"):
        check_edges(tmp_path, [path], rules | {owner: []})
    wider = rules | {owner: ["concurrent.futures", "concurrent.futures.ProcessPoolExecutor"]}
    for source in (
        "import concurrent.futures",
        "from concurrent.futures import ProcessPoolExecutor",
    ):
        (tmp_path / path).write_text(source + "\n")
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [path], wider)
