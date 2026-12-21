"""Contract: strict values, and no rejected content in errors."""

import json
from pathlib import Path

import pytest

from mikrobi.runtime.config import ConfigError, RuntimeConfig, load

SECRET = "synthetic-secret"


def written(tmp_path: Path, text: str) -> str:
    path = tmp_path / "config.json"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_valid_config_loads(tmp_path: Path) -> None:
    text = json.dumps({"drain_seconds": 1.5, "health_port": 8099})
    assert load(written(tmp_path, text)) == RuntimeConfig(drain_seconds=1.5, health_port=8099)
    assert load(written(tmp_path, "{}")) == RuntimeConfig()
    assert RuntimeConfig().health_port is None


@pytest.mark.parametrize(
    "text",
    [
        '{"drain_seconds": 0}',
        '{"drain_seconds": 30.5}',
        '{"drain_seconds": NaN}',
        '{"drain_seconds": Infinity}',
        '{"drain_seconds": true}',
        f'{{"drain_seconds": "{SECRET}"}}',
        '{"health_port": 1023}',
        '{"health_port": 65536}',
        '{"health_port": 8099.0}',
        '{"health_port": true}',
        f'{{"health_port": "{SECRET}"}}',
        f'{{"{SECRET}": 1}}',
        f'{{"token": "{SECRET}"}}',
        f'{{"token": "{SECRET}"',
        f'["{SECRET}"]',
        pytest.param("[" * 200_000, id="too deep"),
        "",
    ],
)
def test_rejected_config_never_quotes_its_content(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load(written(tmp_path, text))
    # A chained JSONDecodeError would hold the whole document in `doc`.
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert SECRET not in repr(caught.value)


def test_unreadable_files_are_rejected_without_their_content(tmp_path: Path) -> None:
    binary = tmp_path / "config.json"
    binary.write_bytes(b"\xff" + SECRET.encode())
    for path in (binary, tmp_path / SECRET):
        with pytest.raises(ConfigError) as caught:
            load(str(path))
        assert caught.value.__context__ is None
        assert SECRET not in repr(caught.value)
