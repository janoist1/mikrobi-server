"""One language per process, and no word of it in the code outside its pack."""

import importlib
import tomllib
from pathlib import Path
from unicodedata import combining

import pytest

from mikrobi import language
from tools.gates.inventory import ROOT
from tools.gates.source import check_edges

SOURCE = ROOT / "src/mikrobi"
ADAPTER = ROOT / "addon/v1"
PACK = SOURCE / "language/hu"
# The question and the answer of the offline doubles, which are test data.
DOUBLES = {"providers.py"}
# Later batches of SV-079 clear these. Take a file out with its last accented letter, add none.
OPEN = set(
    """
    """.split()
)


def accented(text: str) -> bool:
    return any(combining(c) or (c.isalpha() and not c.isascii()) for c in text)


def with_accents(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix != ".pyc"
        and not path.is_relative_to(PACK)
        and accented(path.read_text(encoding="utf-8"))
    }


def test_accented_letters_are_in_the_pack_only() -> None:
    assert (PACK / "words.py").is_file()
    found = with_accents(SOURCE)
    assert not found - OPEN, "move these words to the language pack"
    assert not OPEN - found, "clean, or gone: take them off the list"
    assert with_accents(ADAPTER) == DOUBLES, "move these words to the language pack"


@pytest.mark.parametrize(
    ("text", "found"),
    [("állj", True), ("a\u0301llj", True), ("„…” – 😊 ½ m²", False), ("allj", False)],
)
def test_what_counts_as_an_accented_letter(text: str, found: bool) -> None:
    assert accented(text) is found


@pytest.mark.parametrize("value", [None, "hu"])
def test_hungarian_is_the_default(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    monkeypatch.delenv("MIKROBI_LANGUAGE", raising=False)
    if value is not None:
        monkeypatch.setenv("MIKROBI_LANGUAGE", value)
    assert importlib.reload(language).pack.__name__ == "mikrobi.language.hu"


@pytest.mark.parametrize("value", ["", "en", "HU", "hu-HU"])
def test_any_other_language_stops_the_start(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("MIKROBI_LANGUAGE", value)
    with pytest.raises(ValueError, match="^MIKROBI_LANGUAGE must be hu"):
        importlib.reload(language)


def test_only_the_choice_reads_the_environment(tmp_path: Path) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mikrobi"]["quality"]
    chooser = Path("src/mikrobi/language/__init__.py")
    neighbor = chooser.with_name("text.py")
    grants = {str(chooser): config["adapter_imports"][str(chooser)]}
    assert grants == {str(chooser): ["os.getenv"]}
    (tmp_path / chooser.parent).mkdir(parents=True)
    (tmp_path / chooser).write_text("from os import getenv\n")
    check_edges(tmp_path, [chooser], config["imports"], grants)
    for code in ("from os import getenv", "import os", "from mikrobi.dialogue import prompt"):
        (tmp_path / neighbor).write_text(code)
        with pytest.raises(ValueError, match="forbidden import"):
            check_edges(tmp_path, [chooser, neighbor], config["imports"], grants)


def test_the_ported_words_keep_their_notice() -> None:
    notice = language.__doc__ or ""
    assert "Copyright (c) 2025 xinnan-tech" in notice and "d1aba69b" in notice
    assert "The above copyright notice and this permission notice shall be included" in notice
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in notice
