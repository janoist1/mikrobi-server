"""The real admission, handshake, registry and session around a synthetic transport."""

import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from mikrobi.adapters.v1.hello.admission import Handshake, native
from mikrobi.adapters.v1.hello.negotiation import Server
from mikrobi.identity.admission import AccessControl, DeviceListener, Limits
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Clocks, Device, Directory, Household
from mikrobi.identity.principals import Board
from mikrobi.identity.quotas import Quota
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.resume.ownership import Owner, Owners
from mikrobi.sessions.resume.records import Exchange
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import Peer, waiting

CORE = ["half_duplex", "cancel", "playout"]
CAPS = frozenset([*CORE, "resume", "jobs"])
LISTENER = DeviceListener("sim.test", frozenset(Board))


def text(turn: int) -> Exchange:
    return Exchange(f"heard {turn}", f"spoken {turn}")


def turns(context: tuple[Exchange, ...]) -> list[int]:
    return [int(entry.heard.split()[1]) for entry in context]


def hello(sid: str | None = None, turn: int = 0, jobs: tuple[tuple[str, int], ...] = ()) -> str:
    caps = [*CORE, "resume", "jobs"]
    base = dict(type="hello", v=1, board="sim", minor=0, build="b", caps=caps, max_payload=512)
    message: dict[str, Any] = base | {"up": [20], "down": [20]}
    if sid is not None:
        offered = [{"id": name, "revision": revision} for name, revision in jobs]
        message["resume"] = {"sid": sid, "turn": turn, "jobs": offered}
    return json.dumps(message)


class Link:
    """One connection as SV-063 will compose it. All frames of the server pass its guard."""

    def __init__(self, stack: AsyncExitStack[Any], transport: Peer) -> None:
        self.stack = stack
        self.transport = transport
        self.errors: list[str] = []
        self.dispatched: list[int] = []
        self.peer: Handshake
        self.owner: Owner
        self.ack: dict[str, Any] = {}

    def finish(self, message: str, code: int) -> None:
        self.errors.append(message)
        if hasattr(self, "guard"):
            self.guard.abort(code)

    def upgrade(self) -> None:
        """The 101 alone. The listener claims in the same loop step."""
        written: list[int] = []
        assert self.peer.upgrade(lambda: written.append(101)) is None and written == [101]

    def claim(self, rig: "Rig") -> Owner | None:
        """The 101 is out, so without an owner only a close is left."""
        owner = None
        try:
            owner = rig.owners.claim(self.peer)
        finally:
            if owner is None:
                self.transport.abort(1008)
        return owner

    def own(self, rig: "Rig") -> None:
        self.upgrade()
        owner = self.claim(rig)
        assert owner is not None
        self.owner = self.stack.enter_context(owner)
        self.guard = owner.guard(self.transport)

    async def greet(self, message: str) -> str | None:
        """Answer a hello and open the session. The state, or None after a refusal."""
        if self.peer.receive(message) is None or not await self.peer.send_ack(self.guard):
            return None
        sent = self.transport.sent[-1]
        assert isinstance(sent, str)
        self.ack = json.loads(sent)
        self.session = self.peer.session
        self.owner.bind(self.session)
        await self.stack.enter_async_context(self.session.open())
        return str(self.ack["resume_state"])

    @property
    def sid(self) -> str:
        return str(self.ack["sid"])

    def control(self, kind: str, turn: int) -> str:
        return json.dumps({"type": kind, "v": 1, "sid": self.sid, "turn": turn})

    async def turn(self, number: int, end: str = "turn_end") -> Fence:
        """Open, remember and end one turn the way that `end` names."""

        async def work(fence: Fence) -> str:
            return self.control("turn_end", number)

        fence = self.session.start(
            number, work if end == "turn_end" else waiting, self.control("cancel", number)
        )
        assert self.session.on_cancel(fence, "tts", self.dispatched.append)
        assert self.owner.remember(number, text(number))
        if end == "cancel":
            assert self.session.cancel(fence, self.control("cancel", number))
        elif end == "cancelled":
            assert self.session.peer_cancel(fence, self.control("cancelled", number))
        await settle()
        return fence


class Rig:
    def __init__(self) -> None:
        self.clock = Clock()
        self.directory = Directory(
            Clocks(utc_ms=lambda: 100, monotonic_ms=lambda: self.clock.now // 1000)
        )
        self.access = AccessControl(self.directory, Limits(4, 0, Quota(0), 0, 1))
        self.sids = iter(f"s{n}" for n in range(1, 1000))
        for home in ("a", "b"):
            self.directory.put_household(Household("home-" + home, CAPS, Quota(1000)))
        self.enroll("robot-a", "device-a", "home-a")
        self.enroll("robot-b", "device-b", "home-b")
        self.restart()

    def restart(self) -> None:
        self.owners = Owners(self.clock, self.access.is_current, self.directory.holds)

    def assign(self, device: str, principal: str, home: str, *, enabled: bool = True) -> None:
        self.directory.put_device(
            Device(device, home, principal, Board.SIM, Quota(1000), enabled=enabled)
        )

    def enroll(self, principal: str, device: str, home: str) -> None:
        self.assign(device, principal, home)
        self.directory.enroll(
            principal, Board.SIM, Credential(Digest.of("fixture-" + principal), 1, 0, 200)
        )

    @asynccontextmanager
    async def link(
        self,
        principal: str = "robot-a",
        *,
        own: bool = True,
        server: Server | None = None,
        transport: Peer | None = None,
    ) -> AsyncIterator[Link]:
        async with AsyncExitStack[Any]() as stack:
            link = Link(stack, transport or Peer())
            headers = [
                ("Host", LISTENER.authority),
                ("Upgrade", "websocket"),
                ("Sec-WebSocket-Protocol", "mikrobi.v1"),
                ("Authorization", "Bearer fixture-" + principal),
            ]
            peer = await stack.enter_async_context(
                native(
                    self.access,
                    LISTENER,
                    "GET",
                    "/mikrobi/v1/",
                    headers,
                    secure=True,
                    clock=self.clock,
                    server=server or Server(CAPS),
                    new_sid=self.sids.__next__,
                    utc_ms=lambda: 0,
                    finish=link.finish,
                    lookup=self.owners.lookup,
                )
            )
            assert isinstance(peer, Handshake), peer
            link.peer = peer
            if own:
                link.own(self)
            yield link

    @asynccontextmanager
    async def session(
        self, message: str | None = None, principal: str = "robot-a"
    ) -> AsyncIterator[Link]:
        async with self.link(principal) as link:
            assert await link.greet(message or hello()) is not None
            yield link
