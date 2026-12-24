"""The v1 WSS listener, on loopback unless the caller names an address. SV-063 interface 1.

    async with listening(house, tls, providers, clock) as listener:
        listener.port, listener.authority

Preconditions
    `tls` is a server context whose certificate names the authority's host.
    `house` holds the synthetic households (house.py). `providers` opens the provider set (providers.py).
Invariants
    It binds to `address` only, which is 127.0.0.1 by default, and serves one route,
    `/mikrobi/v1/`. It admits only `boards`, which are sim robots by default.
    At most SLOTS robots are connected. One more is refused with 503 and spends nothing.
    Resume records, the tool ledger and the identities live in memory, and end with it.
    Without `data` so does everything else. With it memory.py keeps what was said there
    and persona.py looks there for the owner's own persona. families.py keeps what the
    households asked for there, with notes on their days.
    A robot can only tell its state and change its volume, when somebody says so (reads.py).
    A turn offers a tool to the model only if the private folder `home` names devices of that
    household (homes.py). It needs `data`.
Postconditions
    changed() ends every session whose admission is void. Call it after each owner change.
    On exit every robot gets `goodbye(shutdown)` and 1000, or loses its transport after
    DRAIN_S. Then no task or timer of the listener is left and no robot is served.
    The loop may need one more poll to close a TLS transport whose peer ended just now.
"""

import ssl
from asyncio import Event, Server, TaskGroup, get_running_loop, timeout, wait
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from time import time_ns

from aiohttp import web

from addon.v1.clock import Monotonic
from addon.v1.connection import Connection, Shared, Taken, refuse
from addon.v1.families import families
from addon.v1.homes import opened_homes
from addon.v1.house import House
from addon.v1.memory import remembering
from addon.v1.persona import persona
from addon.v1.providers import Open
from addon.v1.reads import Reads
from mikrobi.identity.admission import AccessControl, DeviceListener, Limits
from mikrobi.identity.directory import Clocks, Directory
from mikrobi.identity.principals import Board
from mikrobi.identity.quotas import Quota
from mikrobi.runtime.diagnostics import error_name, report
from mikrobi.sessions.core.ports import Clock
from mikrobi.sessions.resume.ownership import Owners
from mikrobi.storage.store import Place

LOOPBACK = "127.0.0.1"
SLOTS = 4
DRAIN_S = 2
REQUEST_S = 10  # A connection that sends no request.
HANDSHAKE_S = 5
CLOSE_S = 1  # The rest of an orderly TLS close.


def utc_ms() -> int:
    return time_ns() // 1_000_000


class Listener:
    def __init__(self, shared: Shared, directory: Directory, port: int) -> None:
        self.shared = shared
        self.directory = directory
        self.port = port
        self.connections: set[Connection] = set()
        self.failures = 0
        self._stopping = False
        self._idle = Event()
        self._idle.set()

    @property
    def authority(self) -> str:
        return self.shared.listener.authority

    def connected(self, place: Place) -> Connection | None:
        """The one with the open session of this robot."""
        ours = (c for c in self.connections if c.place == place)
        return next((c for c in ours if c.session is not None and c.session.check()), None)

    def forget(self, place: Place) -> None:
        """No later prompt has what was deleted of this robot, also not after a reconnect."""
        for connection in self.connections:
            if connection.place == place:
                connection.forget()
        if (modes := self.shared.modes.get(place)) is not None:  # It outlives them.
            modes.latest.clear()
        self.shared.owners.forget(lambda scope: Place.of(scope) == place)

    def changed(self) -> None:
        self.shared.owners.check()

    async def handle(self, request: web.BaseRequest) -> web.StreamResponse:
        if self._stopping:
            return refuse(503)
        connection = Connection(self.shared, request)
        self.connections.add(connection)
        self._idle.clear()
        try:
            return await connection.run()
        except Exception as error:
            # Not left to aiohttp, which logs it and answers with an HTTP 500, also behind a 101.
            self.failures += 1
            report("connection_failed", error=error_name(type(error)))
            connection.link.abort(1011)
            return Taken()
        finally:
            self.connections.discard(connection)
            if not self.connections:
                self._idle.set()

    async def stop(self) -> None:
        self._stopping = True
        with suppress(TimeoutError):
            async with timeout(DRAIN_S), TaskGroup() as group:
                for connection in tuple(self.connections):
                    group.create_task(connection.goodbye())
                await self._idle.wait()


@asynccontextmanager
async def listening(
    house: House,
    tls: ssl.SSLContext,
    providers: Open,
    clock: Clock | None = None,
    *,
    host: str = LOOPBACK,
    address: str = LOOPBACK,
    port: int = 0,
    slots: int = SLOTS,
    boards: frozenset[Board] = frozenset({Board.SIM}),
    utc_ms: Callable[[], int] = utc_ms,
    data: Path | None = None,
    home: Path | None = None,
) -> AsyncIterator[Listener]:
    """`host` is the name in the certificate. The socket is bound to `address` in any case."""
    clock = clock or Monotonic()
    directory = Directory(Clocks(utc_ms=utc_ms, monotonic_ms=lambda: clock.now // 1_000))
    house.enroll(directory, utc_ms())
    access = AccessControl(directory, Limits(slots, 0, Quota(0), 0, 1))
    owners = Owners(clock, access.is_current, directory.holds)
    reads = Reads(clock, access.is_current, boards)
    server = web.Server(
        lambda request: listener.handle(request),
        access_log=None,
        keepalive_timeout=REQUEST_S,
        lingering_time=0,
    )
    # The memories close last, after the last word of every session.
    async with (
        remembering(data, house, utc_ms) as (store, memories, asked),
        opened_homes(home, house, store) as homes,
        providers(clock) as chosen,
    ):
        who = persona(data)
        contexts = await families(clock, store, memories, asked)
        bound: Server = await get_running_loop().create_server(
            server,
            address,
            port,
            ssl=tls,
            ssl_handshake_timeout=HANDSHAKE_S,
            ssl_shutdown_timeout=CLOSE_S,
            start_serving=False,
        )
        port = bound.sockets[0].getsockname()[1]
        # The authority is the exact Host value, so it exists only behind the bind.
        shared = Shared(
            clock,
            utc_ms,
            DeviceListener(f"{host}:{port}", boards),
            access,
            owners,
            reads,
            chosen,
            memories,
            asked,
            who,
            contexts,
            homes,
        )
        listener = Listener(shared, directory, port)
        contexts.follow(listener.forget)
        expiry = get_running_loop().create_task(owners.expire())
        digesting = get_running_loop().create_task(
            contexts.digest(chosen.digest, lambda: any(c.talking for c in listener.connections))
        )
        try:
            await bound.start_serving()
            yield listener
        finally:
            bound.close()
            digesting.cancel()
            await listener.stop()
            await server.shutdown(CLOSE_S)
            expiry.cancel()
            await wait({expiry, digesting})
            await contexts.settled()
