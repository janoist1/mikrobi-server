"""The one reader of private files: what it refuses, and that it tells neither folder nor content."""

import os
import traceback
from pathlib import Path

import pytest

from addon.v1 import private
from addon.v1.private import PrivateFileError, read_private

SECRET = b"synthetic-secret"


@pytest.fixture
def file(tmp_path: Path) -> Path:
    path = tmp_path / "home.token"
    path.write_bytes(SECRET)
    path.chmod(0o600)
    return path


def refused(path: Path, limit: int = 100) -> str:
    with pytest.raises(PrivateFileError) as caught:
        read_private(path, limit)
    told = "".join(traceback.format_exception_only(caught.value))
    assert str(path.parent) not in told and SECRET.decode() not in told
    return str(caught.value)


def test_a_private_file_is_read_up_to_the_limit(file: Path) -> None:
    assert read_private(file, len(SECRET)) == SECRET
    assert refused(file, len(SECRET) - 1) == "SIZE"


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o700, 0o400, 0o4600])
def test_only_the_mode_0600_is_private(mode: int, file: Path) -> None:
    file.chmod(mode)
    assert refused(file) == "UNSAFE"


def test_a_file_of_somebody_else(file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(private, "geteuid", lambda: os.geteuid() + 1)
    assert refused(file) == "UNSAFE"


def test_no_link_pipe_or_folder(file: Path) -> None:
    link, pipe, folder = (file.with_name(name) for name in ("link", "pipe", "folder"))
    link.symlink_to(file)
    os.mkfifo(pipe, 0o600)
    folder.mkdir(mode=0o700)
    assert [refused(path) for path in (link, pipe, folder)] == ["FILE", "UNSAFE", "UNSAFE"]


def test_a_missing_file_tells_only_its_name(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError) as caught:
        read_private(tmp_path / "persona.txt", 1)
    assert str(caught.value) == "persona.txt"
