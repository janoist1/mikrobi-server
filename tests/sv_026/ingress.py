"""An ingress as the Supervisor has one, and a parent who uses the page through it.

It puts its own path in front, drops the headers that only it may set, and names the signed-in user.
That is how the Supervisor is documented. No real one was asked.
"""

import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path

import pytest
from aiohttp import ClientResponse, ClientSession, web

from addon.supervisor.status import USER, State, showing
from addon.v1.providers import SETS, Open
from tests.integration.v1.rig import Lab, Tls, lab

LOOPBACK = "127.0.0.1"
PARENT = "0123456789abcdef0123456789abcdef"
PREFIX = "/api/hassio_ingress/synthetic/"
OURS = {"host", "content-length", "transfer-encoding", USER.lower(), "x-forwarded-for"}


@asynccontextmanager
async def ingress(target: int, user: str = PARENT, port: int = 0) -> AsyncIterator[str]:
    """The address of the page for a browser that is signed in as this user."""

    async def forward(request: web.Request) -> web.Response:
        path = request.raw_path.removeprefix(PREFIX)
        headers = {k: v for k, v in request.headers.items() if k.lower() not in OURS}
        async with client.request(
            request.method,
            f"http://{LOOPBACK}:{target}/{path}",
            headers=headers | {USER: user},
            data=await request.read(),
            allow_redirects=False,
        ) as reply:
            kept = {k: v for k, v in reply.headers.items() if k.lower() not in OURS}
            return web.Response(status=reply.status, headers=kept, body=await reply.read())

    app = web.Application()
    app.router.add_route("*", PREFIX + "{path:.*}", forward)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    async with ClientSession(auto_decompress=False) as client:
        await runner.setup()
        try:
            await web.TCPSite(runner, LOOPBACK, port).start()
            yield f"http://{LOOPBACK}:{runner.addresses[0][1]}{PREFIX}"
        finally:
            await runner.cleanup()


@dataclass
class Parent:
    """Reads a page and sends its forms. `text` is the last page."""

    client: ClientSession
    base: str
    headers: dict[str, str] = field(default_factory=dict)
    text: str = ""
    status: int = 0

    async def _took(self, reply: ClientResponse) -> str:
        self.status, self.text = reply.status, await reply.text()
        assert "default-src 'none'" in reply.headers["Content-Security-Policy"]
        assert reply.headers["Cache-Control"] == "no-store"
        return self.text

    async def get(self, path: str = "") -> str:
        async with self.client.get(self.base + path, headers=self.headers) as reply:
            return await self._took(reply)

    async def post(self, path: str, **fields: str) -> str:
        """With the token of the last page, as its form would."""
        data = {"token": self.token} | fields
        async with self.client.post(self.base + path, data=data, headers=self.headers) as reply:
            return await self._took(reply)

    @property
    def token(self) -> str:
        found = re.search('name="token" value="([0-9a-f]+)"', self.text)
        return found[1] if found else ""

    @property
    def shown(self) -> str:
        """The words without the markup."""
        body = self.text.partition("<body>")[2]
        return " ".join(unescape(re.sub(r"<[^>]*>", " ", body)).split())


@asynccontextmanager
async def visiting(state: State) -> AsyncIterator[Parent]:
    async with (
        showing(state, address=LOOPBACK, port=0, peer=LOOPBACK) as port,
        ingress(port) as base,
        ClientSession() as client,
    ):
        yield Parent(client, base)


@dataclass
class Family:
    """The whole server with a page for household h1. Another household lives in it too."""

    room: Lab
    state: State
    parent: Parent

    def say(self, id: str, question: str, answer: str = "", *, robot: int = 0, at: int = 0) -> None:
        """`at` is the time in UTC milliseconds, or 0 for now."""
        ours = self.room.house.robots[robot]
        place = next(p for p in self.room.listener.shared.memories if p.device == ours.name)
        memory = self.room.listener.shared.memories[place]
        clock: Callable[[], int] = memory._utc_ms
        if at:
            memory._utc_ms = lambda: at
        memory.begin(id, question)
        memory.heard(id, answer)
        memory._utc_ms = clock


@asynccontextmanager
async def living(
    tls: Tls,
    patch: pytest.MonkeyPatch,
    data: Path,
    *,
    devices: int = 1,
    providers: Open = SETS["doubles"],
) -> AsyncIterator[Family]:
    async with lab(tls, patch, devices=devices, providers=providers, data=data) as room:
        state = State(listener=room.listener, readers=frozenset({PARENT}))
        async with visiting(state) as parent:
            yield Family(room, state, parent)
