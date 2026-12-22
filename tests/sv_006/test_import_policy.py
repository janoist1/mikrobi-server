"""The thread bridge needs a mutex without process control or thread creation."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.source import check_edges


def test_only_declared_lock_member_is_available(tmp_path: Path) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    rules = config["tool"]["mikrobi"]["quality"]["imports"]
    owner = "mikrobi.sessions.core"
    path = Path("src/mikrobi/sessions/core/mailbox.py")
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_text("from threading import Lock\n")
    check_edges(tmp_path, [path], rules)
    with pytest.raises(ValueError, match="forbidden import"):
        check_edges(tmp_path, [path], rules | {owner: []})
    wider = rules | {owner: ["threading", "threading.Thread", "threading.excepthook"]}
    for source in (
        "import threading",
        "from threading import Thread",
        "from threading import excepthook",
    ):
        (tmp_path / path).write_text(source + "\n")
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [path], wider)
