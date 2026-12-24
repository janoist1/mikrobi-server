"""From the options and files of the owner to the private folder, and what is said if one is wrong."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from addon.supervisor import prepare
from addon.supervisor.prepare import Prepared, SetupError
from tests.pr_030.private import BEARER, put, settle, write
from tools.talk.folder import FolderError

GIVE_UP_ROOT = prepare.become_user
type Files = tuple[Path, Path]
OPTIONS: dict[str, Any] = {"providers": "doubles", "daily_limit_eur": 2, "daily_turns": 300}
SECRETS = {"speech_key": "syntheticSpeechKey", "gateway_key": "synthetic-gateway-key"}
LIVE = {
    **OPTIONS,
    **SECRETS,
    "providers": "live",
    "speech_region": "synthregion",
    "gateway_url": "https://gateway.invalid/v1",
    "gateway_model": "synthetic-model",
}
HOME = '[h1]\nurl = "http://homeassistant:8123"\n\n[[h1.devices]]\nname = "lámpa"\n'
HOME += 'kind = "light"\nentity = "light.example"\n'


class Addon:
    def __init__(self, root: Path, files: Files) -> None:
        self.data, self.config = root / "data", root / "config"
        self.data.mkdir()
        write(self.config, files, port=prepare.PORT)
        for path in self.config.iterdir():  # As a network share leaves them.
            path.chmod(0o644)
        self.choose(OPTIONS)

    def choose(self, options: object) -> None:
        put(self.data / "options.json", json.dumps(options).encode())

    def prepare(self, *, loopback: bool = True) -> Prepared:
        return prepare.prepare(self.data, self.config, loopback=loopback)


@pytest.fixture
def addon(tmp_path: Path, loopback_files: Files, monkeypatch: pytest.MonkeyPatch) -> Addon:
    """Never as root, or pytest itself would give up its rights. check_addon.py really does."""
    monkeypatch.setattr(prepare, "become_user", lambda root: root.mkdir(mode=0o700, exist_ok=True))
    return Addon(tmp_path, loopback_files)


def modes(folder: Path) -> set[int]:
    return {path.stat().st_mode & 0o077 for path in (folder, *folder.rglob("*"))}


def test_the_doubles_need_no_key(addon: Addon) -> None:
    made = addon.prepare()
    assert made.options.live is None and made.home.bearer == BEARER
    assert made.root == addon.data / "mikrobi" and made.data == made.root / "memory-doubles"
    assert modes(made.root) == {0}
    assert BEARER not in repr(made)


def test_live_gets_everything(addon: Addon) -> None:
    addon.choose(LIVE | {"home_token": "synthetic-home-token"})
    (addon.config / "persona.txt").write_text("Egy kedves teáskanna vagy.")
    (addon.config / "home.toml").write_text(HOME)
    made = addon.prepare()
    assert made.options.live is not None and not made.options.live.unmetered
    assert made.options.live.gateway.endpoint == "https://gateway.invalid/v1/chat/completions"
    assert made.data == made.root / "memory" and modes(made.root) == {0}
    assert (made.data / "persona.txt").read_text() == "Egy kedves teáskanna vagy."
    assert (made.private / "home-h1.token").read_text() == "synthetic-home-token"
    everything = b"".join(p.read_bytes() for p in made.root.rglob("*") if p.is_file())
    assert not any(value.encode() in everything for value in SECRETS.values())


def test_a_restart_takes_the_files_of_now_and_keeps_the_memory(addon: Addon) -> None:
    addon.choose(LIVE | {"home_token": "synthetic-home-token"})
    (addon.config / "persona.txt").write_text("Egy kedves teáskanna vagy.")
    (addon.config / "home.toml").write_text(HOME)
    made = addon.prepare()
    put(made.data / "mikrobi.sqlite3", b"what was said")
    (addon.config / "persona.txt").unlink()
    (addon.config / "home.toml").unlink()
    again = addon.prepare()
    assert {path.name for path in again.data.iterdir()} == {"mikrobi.sqlite3"}
    assert not list(again.private.glob("home*"))


def test_a_planted_link_is_not_followed(addon: Addon, tmp_path: Path) -> None:
    """Neither one that the server left in its folder nor one in the owner's."""
    made, outside = addon.prepare(), tmp_path / "outside"
    outside.write_text("untouched")
    (addon.config / "persona.txt").write_text("Egy kedves teáskanna vagy.")
    (made.data / "persona.txt").symlink_to(outside)
    addon.prepare()
    assert outside.read_text() == "untouched"
    (addon.config / "persona.txt").unlink()
    (addon.config / "persona.txt").symlink_to(outside)
    with pytest.raises(SetupError, match="persona.txt cannot be read"):
        addon.prepare()


def test_the_gateway_may_be_another_addon(addon: Addon) -> None:
    addon.choose(LIVE | {"gateway_url": "http://local-gateway:4000/v1"})
    found = addon.prepare().options.live
    assert found is not None and found.gateway.plain
    assert not found.unmetered  # The day limit needs its reports.


@pytest.mark.parametrize(
    "options,reason",
    [
        ([], "incomplete or wrong"),
        ({"providers": "doubles"}, "incomplete or wrong"),
        (OPTIONS | {"providers": "azure"}, "incomplete or wrong"),
        (OPTIONS | {"daily_turns": True}, "incomplete or wrong"),
        (OPTIONS | {"providers": "live"}, "Empty options: speech_key, speech_region, gat"),
        (LIVE | {"gateway_key": None}, "Empty options: gateway_key"),
        (
            LIVE | {"speech_key": "bad key"},
            "one of these options is wrong: speech_key, speech_region",
        ),
        # Plain HTTP would carry what the child said, and the key, over the network.
        (
            LIVE | {"gateway_url": "http://gateway:4000/v1"},
            "one of these options is wrong: gateway_url",
        ),
        (
            LIVE | {"gateway_url": "http://127.0.0.1:4000/v1"},
            "one of these options is wrong: gateway_url",
        ),
        (
            LIVE | {"gateway_url": "http://192.0.2.7:4000/v1"},
            "one of these options is wrong: gateway_url",
        ),
    ],
)
def test_a_wrong_option_is_named_and_not_quoted(
    options: dict[str, Any], reason: str, addon: Addon
) -> None:
    addon.choose(options)
    with pytest.raises(SetupError, match=reason) as caught:
        addon.prepare()
    assert "bad key" not in str(caught.value) and "4000" not in str(caught.value)


def test_missing_and_wrong_files(addon: Addon) -> None:
    (addon.config / "home.toml").write_text(HOME)
    with pytest.raises(SetupError, match="home_token"):
        addon.prepare()
    addon.choose(OPTIONS | {"home_token": "synthetic-home-token"})
    (addon.config / "home.toml").write_text("[h2]")
    with pytest.raises(FolderError, match="HOUSEHOLD"):
        addon.prepare()
    (addon.config / "home.toml").unlink()
    (addon.config / "persona.txt").write_bytes(bytes(prepare.MAX_BYTES + 1))
    with pytest.raises(SetupError, match="is larger than"):
        addon.prepare()
    (addon.config / "persona.txt").unlink()
    (addon.config / "server.key").unlink()
    with pytest.raises(SetupError, match="Missing in .*: server.key"):
        addon.prepare()
    with pytest.raises(FileNotFoundError):
        prepare.prepare(addon.config, addon.config)


def test_the_port_of_the_robot_is_that_of_the_container(addon: Addon) -> None:
    (addon.config / "server.toml").unlink()
    settle(addon.config, port=prepare.PORT + 1, address="192.168.7.7")
    with pytest.raises(SetupError, match=str(prepare.PORT)):
        addon.prepare(loopback=False)
    settle(addon.config, port=prepare.PORT, address="192.168.7.7")
    assert addon.prepare(loopback=False).home.port == prepare.PORT


def test_root_reads_first_and_writes_only_as_the_user(
    addon: Addon, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[str] = []
    owned: set[str] = set()
    root = addon.prepare().root
    (root / "stray").symlink_to("/nonexistent")

    def chown(path: Path, uid: int, gid: int, *, follow_symlinks: bool) -> None:
        assert uid == gid == prepare.USER and not follow_symlinks
        owned.add(Path(path).resolve().name if path.name == "." else Path(path).name)

    made = prepare.settle
    gathered = prepare.gather

    def gather(config: Path) -> dict[str, bytes]:
        done.append("gather")
        return gathered(config)

    def settled(*args: Any) -> tuple[Path, Path]:
        done.append("settle")
        return made(*args)

    monkeypatch.setattr(prepare, "become_user", GIVE_UP_ROOT)
    monkeypatch.setattr(prepare, "gather", gather)
    monkeypatch.setattr(prepare, "settle", settled)
    user = os.geteuid()
    monkeypatch.setattr(os, "chown", chown)
    monkeypatch.setattr(os, "geteuid", lambda: user if "setuid" in done else 0)
    for name in ("setgroups", "setgid", "setuid"):
        monkeypatch.setattr(os, name, lambda _, name=name: done.append(name))
    addon.prepare()
    assert done == ["gather", "setgroups", "setgid", "setuid", "settle"]
    assert {"mikrobi", "private", "server.key", "stray"} <= owned


def test_who_may_see_the_family_is_named_by_the_options(addon: Addon) -> None:
    assert addon.prepare().options.readers == frozenset(), "nobody by itself"
    addon.choose(OPTIONS | {"page_users": " 0123abcd, 4567-ef,"})
    assert addon.prepare().options.readers == {"0123abcd", "4567-ef"}
    addon.choose(OPTIONS | {"page_users": "Kis Zoé"})
    with pytest.raises(SetupError, match="page_users") as caught:
        addon.prepare()
    assert "Zoé" not in str(caught.value)


def test_the_page_gets_no_secret(addon: Addon) -> None:
    addon.choose(LIVE | {"home_token": "synthetic-home-token", "page_users": "0123abcd"})
    told = prepare.shown(addon.prepare().options)
    assert told["Modell"] == "synthetic-model" and told["Home Assistant token"].startswith(
        "megadva"
    )
    text = str(told)
    assert not any(value in text for value in (*SECRETS.values(), "synthetic-home-token"))
    assert "gateway.invalid" not in text and "0123abcd" not in text
    addon.choose(OPTIONS)
    assert prepare.shown(addon.prepare().options)["Home Assistant token"] == "nincs megadva"
