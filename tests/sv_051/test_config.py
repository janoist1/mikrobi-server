"""The manifest: what the Supervisor would accept, and what this add-on must not ask for.

The Supervisor's own schema is no dependency of ours. The rules here are the documented ones.
"""

import re
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from addon.supervisor import prepare, status
from addon.supervisor.spend import EURO, Day
from addon.v1.__main__ import HARD_EXIT_S
from tools.gates.inventory import ROOT

FOLDER = ROOT / "addon/supervisor"
CONFIG: dict[str, Any] = yaml.safe_load((FOLDER / "config.yaml").read_text())
TYPES = re.compile(
    r"(str|bool|email|url|password|port)\??|(int|float)(\([\d.]*,[\d.]*\))?\??|list\([^()]+\)\??"
)
KNOWN = {
    *("name", "version", "slug", "description", "arch", "startup", "boot", "timeout", "ports"),
    *("ports_description", "ingress", "ingress_port", "panel_icon", "panel_title", "watchdog"),
    *("host_network", "hassio_api", "homeassistant_api", "apparmor", "map", "backup"),
    *("options", "schema"),
}


def test_only_known_entries_and_no_image() -> None:
    """A new right, such as privileged or devices, has to be added here on purpose."""
    assert set(CONFIG) == KNOWN
    assert CONFIG["arch"] == ["aarch64"] and CONFIG["boot"] == "manual"
    assert re.fullmatch(r"[a-z0-9_]+", CONFIG["slug"]) and type(CONFIG["version"]) is str
    assert CONFIG["timeout"] > HARD_EXIT_S
    assert CONFIG["backup"] == "cold"


def test_it_asks_for_no_rights() -> None:
    assert not any(CONFIG[name] for name in ("host_network", "hassio_api", "homeassistant_api"))
    assert CONFIG["apparmor"] is True
    assert CONFIG["map"] == [{"type": "addon_config", "read_only": True}]


def test_the_ports() -> None:
    assert CONFIG["ports"] == {f"{prepare.PORT}/tcp": prepare.PORT}
    assert not {8000, 8003, 8080, 8123} & {prepare.PORT, status.PORT}
    assert CONFIG["ingress"] is True and CONFIG["ingress_port"] == status.PORT
    assert f"{status.PORT}/tcp" not in CONFIG["ports"], "the status page would be on the network"
    assert CONFIG["watchdog"] == f"http://[HOST]:[PORT:{status.PORT}]/livez"


def test_options_and_schema() -> None:
    options, schema = CONFIG["options"], CONFIG["schema"]
    assert all(TYPES.fullmatch(kind) for kind in schema.values())
    assert {name for name, kind in schema.items() if not kind.endswith("?")} == set(options)
    assert set(schema) == {
        *("providers", "daily_limit_eur", "daily_turns", "home_token", "page_users"),
        *prepare.SETTINGS,
    }
    secret = {name for name in schema if name.endswith(("_key", "_token"))}
    assert len(secret) == 3 and all(schema[name] == "password?" for name in secret)
    assert options["providers"] == "doubles", "the first start costs nothing"


@pytest.mark.parametrize("limit", [0.5, CONFIG["options"]["daily_limit_eur"], 20])
def test_every_limit_of_the_schema_pays_for_a_turn(limit: float) -> None:
    assert CONFIG["schema"]["daily_limit_eur"] == "float(0.5,20)"
    assert not Day(round(limit * EURO), 1, lambda: 0).over


def test_every_option_has_a_hungarian_name() -> None:
    words = yaml.safe_load((FOLDER / "translations/hu.yaml").read_text())["configuration"]
    assert words.keys() == CONFIG["schema"].keys() and all(w["name"] for w in words.values())


def test_only_the_texts_of_the_page_are_hungarian() -> None:
    """The three sentences of spend.py are spoken, and move into the language pack."""
    names = [*FOLDER.glob("*.py"), *(ROOT / "tools/talk").glob("*")]
    found = {
        path.name
        for path in names
        if path.is_file() and re.search("[áéíóöőúüű]", _without_examples(path.read_text()))
    }
    assert found == {"texts.py", "spend.py"}


def _without_examples(text: str) -> str:
    """The docstring of a module may show a command with a sentence of the family."""
    return text.partition('"""\n\n')[2] if text.startswith('"""') else text
