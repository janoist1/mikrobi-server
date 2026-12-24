"""The owner's command names the devices before the typed yes, and refuses a wrong file."""

from pathlib import Path

import pytest

from tests.sv_032.house import configure
from tools.talk import folder, home


def test_the_devices_are_named_before_the_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: "nem")
    assert folder.device_names(tmp_path) == ()
    assert not home.confirmed(False, ())
    assert "a robot semmit nem kapcsol" in capsys.readouterr().out
    private = configure(tmp_path / "private", "http://127.0.0.1:1")
    names = folder.device_names(private)
    assert not home.confirmed(False, names)
    said = capsys.readouterr().out
    assert "lámpa, fűtés, nappali hőmérséklet" in said and "semmit nem kapcsol" not in said
    weather = '[h1]\nurl = "{url}"\nweather = "weather.sky_one"\n'
    configure(private, "http://127.0.0.1:1", toml=weather)
    assert folder.device_names(private) == ("az időjárás",)
    (private / "home-h1.token").chmod(0o644)
    with pytest.raises(folder.FolderError, match=r"home\.toml vagy a home-h1\.token.*UNSAFE"):
        folder.device_names(private)
