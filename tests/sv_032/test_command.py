"""The owner's command names the devices before it starts, and refuses a wrong file."""

from pathlib import Path

import pytest

from tests.sv_032.house import configure
from tools.talk import folder, home


def test_the_devices_are_named_before_the_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert folder.device_names(tmp_path) == ()
    home.announce(False, ())
    assert "a robot semmit nem kapcsol" in capsys.readouterr().out
    private = configure(tmp_path / "private", "http://127.0.0.1:1")
    names = folder.device_names(private)
    home.announce(False, names)
    said = capsys.readouterr().out
    assert "lámpa, fűtés, nappali hőmérséklet" in said and "semmit nem kapcsol" not in said
    weather = '[h1]\nurl = "{url}"\nweather = "weather.sky_one"\n'
    configure(private, "http://127.0.0.1:1", toml=weather)
    assert folder.device_names(private) == ("az időjárás",)
    (private / "home-h1.token").chmod(0o644)
    with pytest.raises(folder.FolderError, match=r"home\.toml vagy a home-h1\.token.*UNSAFE"):
        folder.device_names(private)
