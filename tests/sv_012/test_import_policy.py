"""Speech gets one text function and one adapter file, not the modules behind them."""

import tomllib
from pathlib import Path

import pytest

from tools.gates.inventory import ROOT
from tools.gates.source import check_edges

OWNER = "mikrobi.providers.asr"


def edges(root: Path, name: str, source: str, *extra: str, declared: bool = True) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    rules = config["tool"]["mikrobi"]["quality"]["imports"]
    rules[OWNER] = [*rules[OWNER], *extra] if declared else []
    path = Path("src/mikrobi/providers/asr") / name
    (root / path.parent).mkdir(parents=True, exist_ok=True)
    (root / path).write_text(source + "\n")
    check_edges(root, [path], rules)


def test_only_declared_normalization_is_available(tmp_path: Path) -> None:
    source = "from unicodedata import normalize"
    edges(tmp_path, "phrases.py", source)
    with pytest.raises(ValueError, match="forbidden import"):
        edges(tmp_path, "phrases.py", source, declared=False)
    for wider in ("import unicodedata", "from unicodedata import lookup"):
        with pytest.raises(ValueError, match="forbidden import"):
            edges(tmp_path, "phrases.py", wider, "unicodedata", "unicodedata.lookup")


@pytest.mark.parametrize("source", ["from importlib import import_module", "import threading"])
def test_worker_side_capabilities_stay_in_one_file(tmp_path: Path, source: str) -> None:
    with pytest.raises(ValueError, match="forbidden import"):
        edges(tmp_path, "turn.py", source)
