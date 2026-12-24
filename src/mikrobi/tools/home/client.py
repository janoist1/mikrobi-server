"""The REST interface of Home Assistant, for one household and its token.

One request is one connection. So no request can meet a connection that the other side has just
closed, which would make its effect uncertain, and nothing here or in aiohttp sends one twice.
"""

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from json import loads

from aiohttp import (
    ClientConnectorError,
    ClientError,
    ClientSession,
    ClientTimeout,
    ConnectionTimeoutError,
    DummyCookieJar,
    TCPConnector,
)

from mikrobi.identity.principals import Redacted
from mikrobi.tools.home.ports import Sent
from mikrobi.tools.home.speech import State

# A lost request, its readback and the state before it stay below the 10 s of silence that a
# reply may have.
LIMITS = ClientTimeout(total=3, connect=2)
STATE_BYTES = 65_536
# Home Assistant checks these before it calls the service.
NOTHING_DONE = frozenset({400, 401, 403, 404, 405})


def _at_home(host: str) -> bool:
    """Private or loopback, by its address or by a name that no public server has."""
    labels = host.lower().split(".")
    if labels[-1].isdecimal() or labels[-1].startswith("0x"):
        # Only four plain numbers. "134744072" is an address as well.
        if len(labels) != 4 or not all(
            label.isdecimal() and str(int(label)) == label and int(label) < 256 for label in labels
        ):
            return False
        first, second = int(labels[0]), int(labels[1])
        return (
            first in (10, 127)
            or (first == 172 and 16 <= second < 32)
            or (first == 192 and second == 168)
        )
    return len(labels) == 1 or labels[-1] == "local" or labels[-2:] == ["home", "arpa"]


def _allowed(url: str) -> bool:
    """Only scheme, host and port. So a URL has no place for a credential.

    The token goes in plain text with http, so that is only for the own network.
    """
    scheme, _, authority = url.partition("://")
    host, colon, port = authority.rpartition(":") if ":" in authority else (authority, "", "")
    return (
        scheme in ("http", "https")
        and host != ""
        and host.isascii()
        and all(letter.isalnum() or letter in ".-_" for letter in host)
        and (scheme == "https" or _at_home(host))
        and (not colon or (port.isdecimal() and len(port) < 6 and 0 < int(port) < 65_536))
    )


class RestAssistant(Redacted):
    """`failed` gets a fixed word for the diagnostics of the server."""

    def __init__(
        self, pool: ClientSession, url: str, token: str, failed: Callable[[str], None]
    ) -> None:
        url = url.removesuffix("/")
        if not _allowed(url):
            raise ValueError("URL")
        if not (0 < len(token) <= 2048 and token.isascii() and token.isprintable()):
            raise ValueError("TOKEN")
        if " " in token:
            raise ValueError("TOKEN")
        self._pool = pool
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"}
        self._failed = failed

    async def read(self, entity: str) -> State | None:
        found = await self._ask("GET", f"/api/states/{entity}")
        if isinstance(found, dict) and found.get("entity_id") == entity:
            value, attributes = found.get("state"), found.get("attributes")
            # An unchanged state is only reported again. Before 2024.4 nothing told that.
            reported = found.get("last_reported", found.get("last_updated"))
            if isinstance(value, str) and isinstance(attributes, dict):
                return State(value, attributes, reported if isinstance(reported, str) else "")
        if found is not None:
            self._failed("ANSWER")
        return None

    async def forecast(self, entity: str) -> list[object] | None:
        """The daily one of a weather entity. This service changes nothing, it only answers."""
        found = await self._ask(
            "POST",
            "/api/services/weather/get_forecasts?return_response",
            {"entity_id": entity, "type": "daily"},
        )
        if found is None:
            return None
        for name in ("service_response", entity, "forecast"):
            found = found.get(name) if isinstance(found, dict) else None
        if isinstance(found, list):
            return found
        self._failed("ANSWER")
        return None

    async def _ask(self, method: str, path: str, data: object = None) -> object:
        """The JSON of an answer, or None after a failure that is reported here."""
        try:
            async with self._pool.request(
                method,
                f"{self._url}{path}",
                json=data,
                headers=self._headers,
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    self._status(response.status)
                    return None
                body = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    body += chunk
                    if len(body) > STATE_BYTES:
                        self._failed("ANSWER")
                        return None
        except (ClientError, OSError, ValueError):  # A TimeoutError is an OSError.
            self._failed("CONNECTION")
            return None
        try:
            found: object = loads(body)
        except (ValueError, RecursionError):
            found = None
        if found is None:
            self._failed("ANSWER")
        return found

    async def call(self, service: str, entity: str, data: Mapping[str, object]) -> Sent:
        domain = entity.partition(".")[0]
        try:
            async with self._pool.post(
                f"{self._url}/api/services/{domain}/{service}",
                json={"entity_id": entity, **data},
                headers=self._headers,
                allow_redirects=False,
            ) as response:
                status = response.status
        except (ClientConnectorError, ConnectionTimeoutError):
            self._failed("CONNECTION")
            return Sent.REFUSED  # There was no connection to send it on.
        except (ClientError, OSError, ValueError):
            self._failed("UNCERTAIN")
            return Sent.UNCERTAIN
        if status == 200:
            return Sent.DONE
        self._status(status)
        return Sent.REFUSED if status in NOTHING_DONE else Sent.UNCERTAIN

    def _status(self, status: int) -> None:
        self._failed("TOKEN" if status in (401, 403) else f"HTTP_{status}")


@asynccontextmanager
async def open_pool() -> AsyncIterator[ClientSession]:
    """It holds no token. No cookie, proxy or redirect can carry one elsewhere."""
    async with ClientSession(
        connector=TCPConnector(force_close=True),
        timeout=LIMITS,
        cookie_jar=DummyCookieJar(),
        trust_env=False,
    ) as pool:
        yield pool
