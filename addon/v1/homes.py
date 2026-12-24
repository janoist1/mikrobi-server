"""The private file that lets a household use its devices in Home Assistant. Without it: nothing.

<folder>/home.toml             0600, one table for each household that has devices
<folder>/home-<household>.token  0600, its long-lived access token and nothing else

docs/ops/home-assistant.md has an example and every word that the events home_rejected and
home_failed can have. A file that cannot be used stops the start, because nobody could tell
which half of it is in force.
"""

import tomllib
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from addon.v1.house import House
from addon.v1.memory import failed as unrecorded
from addon.v1.private import PrivateFileError, read_private
from mikrobi.dialogue.turn.ports import Look
from mikrobi.identity.principals import Redacted, Scope
from mikrobi.runtime.diagnostics import report
from mikrobi.storage.store import Place, Store
from mikrobi.tools.home.client import RestAssistant, open_pool
from mikrobi.tools.home.control import Hand, Home
from mikrobi.tools.home.devices import Device, devices
from mikrobi.tools.home.weather import Sky, entity

FILE = "home.toml"
TOKEN = "home-{}.token"
MAX_BYTES = 65_536


class HomeError(ValueError):
    """A fixed word. It never quotes."""


def failed(reason: str) -> None:
    report("home_failed", error=reason)


@dataclass(frozen=True, slots=True, repr=False)
class Allowed(Redacted):
    """What one household allows."""

    url: str
    token: str
    known: tuple[Device, ...]
    weather: str | None


class Homes:
    def __init__(
        self, homes: Mapping[str, Home], skies: Mapping[str, Sky], store: Store | None
    ) -> None:
        self._homes = homes
        self._skies = skies
        self._store = store

    def hand(self, scope: Scope, sid: str) -> Hand | None:
        """What one admitted robot can reach. None for a household without devices."""
        home = self._homes.get(scope.household)
        if home is None or self._store is None:
            return None
        return Hand(home, self._store, Place.of(scope), sid, unrecorded)

    def look(self, scope: Scope, now: Callable[[], datetime]) -> Look:
        """The weather of its own household, or nothing."""
        sky = self._skies.get(scope.household)
        return lambda question: None if sky is None else sky.look(question, now)


def _read(path: Path) -> str:
    """FileNotFoundError if there is none."""
    try:
        return read_private(path, MAX_BYTES).decode()
    except PrivateFileError as error:
        raise HomeError(str(error)) from None
    except UnicodeDecodeError:
        raise HomeError("TEXT") from None


def load(folder: Path, households: frozenset[str]) -> dict[str, Allowed]:
    """What each household allows. ValueError with a fixed word."""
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
        if not isinstance(table, dict) or table.keys() - {"url", "devices", "weather"}:
            raise HomeError("FIELDS")
        if "url" not in table or not table.keys() & {"devices", "weather"}:
            raise HomeError("FIELDS")
        if type(table["url"]) is not str:
            raise HomeError("URL")
        try:
            token = _read(folder / TOKEN.format(name)).strip()
        except FileNotFoundError:
            raise HomeError("TOKEN") from None
        found[name] = Allowed(
            table["url"],
            token,
            devices(table["devices"]) if "devices" in table else (),
            entity(table["weather"]) if "weather" in table else None,
        )
    return found


@asynccontextmanager
async def opened_homes(
    folder: Path | None, house: House, store: Store | None
) -> AsyncIterator[Homes]:
    """Without a store nobody could tell after a restart what may have happened: no devices."""
    if folder is None or store is None:
        yield Homes({}, {}, None)
        return
    async with open_pool() as pool:
        try:
            homes, skies = {}, {}
            households = frozenset(robot.household for robot in house.robots)
            for name, allowed in load(folder, households).items():
                assistant = RestAssistant(pool, allowed.url, allowed.token, failed)
                if allowed.known:
                    homes[name] = Home(allowed.known, assistant)
                if allowed.weather is not None:
                    skies[name] = Sky(allowed.weather, assistant)
        except ValueError as error:
            report("home_rejected", error=str(error))
            raise
        yield Homes(homes, skies, store)
