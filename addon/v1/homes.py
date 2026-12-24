"""The private file that lets a household use its devices in Home Assistant. Without it: nothing.

<folder>/home.toml             0600, one table for each household that has devices
<folder>/home-<household>.token  0600, its long-lived access token and nothing else

docs/ops/home-assistant.md has an example and every word that the events home_rejected and
home_failed can have. A file that cannot be used stops the start, because nobody could tell
which half of it is in force.
"""

import tomllib
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from os import O_NOFOLLOW, O_NONBLOCK, O_RDONLY, fstat, geteuid
from os import open as os_open
from pathlib import Path
from stat import S_ISREG
from typing import Any

from addon.v1.house import House
from mikrobi.identity.principals import Scope
from mikrobi.runtime.diagnostics import report
from mikrobi.storage.store import Place, Store
from mikrobi.tools.home.client import RestAssistant, open_pool
from mikrobi.tools.home.control import Hand, Home
from mikrobi.tools.home.devices import Device, devices

FILE = "home.toml"
TOKEN = "home-{}.token"
MAX_BYTES = 65_536


class HomeError(ValueError):
    """A fixed word. It never quotes."""


def failed(reason: str) -> None:
    report("home_failed", error=reason)


class Homes:
    def __init__(self, homes: Mapping[str, Home], store: Store | None) -> None:
        self._homes = homes
        self._store = store

    def hand(self, scope: Scope, sid: str) -> Hand | None:
        """What one admitted robot can reach. None for a household without devices."""
        home = self._homes.get(scope.household)
        if home is None or self._store is None:
            return None
        return Hand(home, self._store, Place.of(scope), sid)


def _read(path: Path) -> str:
    """FileNotFoundError if there is none."""
    try:
        descriptor = os_open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    except FileNotFoundError:
        raise
    except OSError:
        raise HomeError("FILE") from None
    with open(descriptor, "rb") as file:
        info = fstat(descriptor)
        if not S_ISREG(info.st_mode) or info.st_uid != geteuid() or info.st_mode & 0o7777 != 0o600:
            raise HomeError("UNSAFE")
        raw = file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HomeError("SIZE")
    try:
        return raw.decode()
    except ValueError:
        raise HomeError("TEXT") from None


def load(
    folder: Path, households: frozenset[str]
) -> dict[str, tuple[str, str, tuple[Device, ...]]]:
    """URL, token and devices of each household. ValueError with a fixed word."""
    try:
        text = _read(folder / FILE)
    except FileNotFoundError:
        return {}
    try:
        tables: dict[str, Any] = tomllib.loads(text)
    except (ValueError, RecursionError):
        raise HomeError("TOML") from None
    if not tables or tables.keys() - households:
        raise HomeError("HOUSEHOLD")
    found = {}
    for name, table in tables.items():
        if not isinstance(table, dict) or table.keys() != {"url", "devices"}:
            raise HomeError("FIELDS")
        if type(table["url"]) is not str:
            raise HomeError("URL")
        try:
            token = _read(folder / TOKEN.format(name)).strip()
        except FileNotFoundError:
            raise HomeError("TOKEN") from None
        found[name] = table["url"], token, devices(table["devices"])
    return found


@asynccontextmanager
async def opened_homes(
    folder: Path | None, house: House, store: Store | None
) -> AsyncIterator[Homes]:
    """Without a store nobody could tell after a restart what may have happened: no devices."""
    if folder is None or store is None:
        yield Homes({}, None)
        return
    async with open_pool() as pool:
        try:
            homes = {
                name: Home(known, RestAssistant(pool, url, token, failed))
                for name, (url, token, known) in load(
                    folder, frozenset(robot.household for robot in house.robots)
                ).items()
            }
        except ValueError as error:
            report("home_rejected", error=str(error))
            raise
        yield Homes(homes, store)
