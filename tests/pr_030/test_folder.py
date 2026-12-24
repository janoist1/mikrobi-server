"""What the private folder has to be. No error quotes a value."""

from pathlib import Path

import pytest

from tests.pr_030.private import BEARER, put, settle, write
from tools.talk.folder import FILES, HOME_NETWORKS, FolderError, load

type Files = tuple[Path, Path]


@pytest.fixture
def private(tmp_path: Path, loopback_files: Files) -> Path:
    return write(tmp_path / "private", loopback_files)


def refused(folder: Path, *, loopback: bool = True) -> str:
    with pytest.raises(FolderError) as raised:
        load(folder, loopback=loopback)
    assert raised.value.__cause__ is None
    return str(raised.value)


def test_a_good_folder(private: Path) -> None:
    home = load(private, loopback=True)
    assert (home.host, home.address, home.port) == ("localhost", "127.0.0.1", 18_443)
    assert home.bearer == BEARER and repr(home) == "Home(redacted)"


@pytest.mark.parametrize("name", [".", *FILES])
def test_nobody_else_may_reach_it(private: Path, name: str) -> None:
    path = private / name
    mode = path.stat().st_mode & 0o777
    for others in (0o040, 0o004, 0o010, 0o002):
        path.chmod(mode | others)
        said = refused(private)
        assert "chmod" in said and (path.name if name != "." else "folder") in said
    path.chmod(mode)
    load(private, loopback=True)


@pytest.mark.parametrize("name", FILES)
def test_a_missing_or_linked_file(private: Path, tmp_path: Path, name: str) -> None:
    moved = (private / name).rename(tmp_path / "moved")
    assert f"{name} does not exist" in refused(private)
    (private / name).symlink_to(moved)
    assert f"{name} is not a regular file" in refused(private)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *(("host", value) for value in ("", "127.0.0.1", "secret host", "a..b", 5)),
        *(("port", value) for value in (0, 443, 1_023, 65_536, "18443")),
        *(("time_source", value) for value in ("", "secret source", 7)),
        *(("bearer", value) for value in ("", "secret token", "a" * 513, 8)),
        *(("address", 9), ("anchor", 1)),
    ],
)
def test_a_wrong_entry_is_named_and_not_quoted(private: Path, name: str, value: object) -> None:
    settle(private, **{name: value})
    said = refused(private)
    assert said == f"Wrong in server.toml: {name}"


def test_missing_and_unknown_entries(private: Path) -> None:
    settle(private, bearer=None, port=None)
    assert refused(private) == "Missing in server.toml: bearer, port"
    settle(private, secretive="value")
    assert "unknown" in refused(private) and "secretive" not in refused(private)
    put(private / "server.toml", b"bearer = secret")
    assert "TOML" in refused(private)


@pytest.mark.parametrize("port", [1_024, 65_535])
def test_the_first_and_the_last_port(private: Path, port: int) -> None:
    settle(private, port=port)
    assert load(private, loopback=True).port == port


def test_only_a_home_network(private: Path) -> None:
    """The first and the last address of each one, and their neighbours."""
    for network in HOME_NETWORKS:
        for address in (network[0], network[-1]):
            settle(private, address=address)
            assert load(private).address == str(address)
        for address in (network[0] - 1, network[-1] + 1):
            settle(private, address=address)
            assert "home network" in refused(private) and str(address) not in refused(private)
    others = ("0.0.0.0", "255.255.255.255", "192.0.2.1", "169.254.0.1", "::1", "fd00::1", "a.test")
    for text in (*others, "", "10.1", "010.0.0.1"):
        settle(private, address=text)
        assert "home network" in refused(private)


def test_loopback_is_for_tests_only(private: Path) -> None:
    assert "home network" in refused(private, loopback=False)


def test_the_robot_would_have_to_accept_the_certificate(private: Path) -> None:
    settle(private, host="other.test")
    assert "would not accept" in refused(private)
    settle(private, anchor="server.crt")
    assert "anchor" in refused(private)
    settle(private)
    for name in ("ca.crt", "server.key"):
        before = (private / name).read_bytes()
        put(private / name, b"secret")
        assert name in refused(private) and "secret" not in refused(private)
        put(private / name, before)
    load(private, loopback=True)
