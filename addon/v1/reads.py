"""The bounded tool registries of the listener, one for each kind of board.

They know `status` and `audio.get`, which read, and `volume` and `audio.set`, which change. The
household policy allows them. Everything else is denied before anything is reserved, whatever a
device advertises or a model asks for. No model can reach one that changes: only the spoken orders
of tools/robot use `volume`, and only the owner's page uses `audio.set`.

SV-023's ledger lives in memory until SV-025. That is enough for these two and for nothing with
a lasting effect: they are absolute values that anybody can turn back, the hearing is gone with a
restart of the robot, and every change reads the present state first.
"""

from asyncio import Event, TaskGroup
from collections.abc import Callable, Iterable, Mapping
from json import dumps, loads
from secrets import token_hex

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Board, DevicePrincipal
from mikrobi.sessions.core.ports import Clock, wait_until
from mikrobi.sessions.core.session import Session
from mikrobi.tools.registry.methods import AUDIO_GET, AUDIO_SET, STATUS, VOLUME
from mikrobi.tools.registry.registry import Registry
from mikrobi.tools.registry.types import Code, Peer, Result, Ticket
from mikrobi.tools.robot.control import State
from mikrobi.tools.robot.hearing import Hearing, Tuned, hearing

METHODS = (STATUS, VOLUME, AUDIO_GET, AUDIO_SET)
ALLOWED = frozenset(method.name for method in METHODS)
STATUS_MS = 5_000
SPOKEN_MS = 2_000
"""Somebody waits for the answer."""


class Reads:
    """One per listener. It shares the ledgers, never a connection's outcome.

    Nobody calls expire(): a ledger keeps a bounded number of calls for each of a few robots.
    """

    def __init__(
        self, clock: Clock, is_current: Callable[[Admission], bool], boards: Iterable[Board]
    ) -> None:
        self.clock = clock
        self.desks: dict[Admission, Desk] = {}
        """The open connections."""
        self.registries = {
            board: Registry(
                board,
                token_hex(8),
                METHODS,
                send=self._send,
                current=is_current,
                now_ms=lambda: clock.now // 1_000,
            )
            for board in boards
        }

    def _send(self, peer: Peer, call: str) -> bool:
        desk = self.desks.get(peer.admission)
        return desk is not None and desk.send(call)

    def open(
        self, session: Session, admission: Admission, sid: str, caps: frozenset[str]
    ) -> "Desk":
        """Pre: the board of the admission is one of `boards`, as the listener checks."""
        assert isinstance(admission.principal, DevicePrincipal)
        registry = self.registries[admission.principal.board]
        peer = Peer(admission, sid, negotiated=caps, allowed=ALLOWED)
        desk = Desk(self.clock, registry, session, peer)
        self.desks[admission] = desk
        return desk

    def close(self, desk: "Desk") -> None:
        self.desks.pop(desk.peer.admission, None)


class Desk:
    """One connection's side, and the Hands of tools/robot for it.

    `receive` is the adapter's service port: checked controls only.
    """

    def __init__(self, clock: Clock, registry: Registry, session: Session, peer: Peer) -> None:
        self._clock = clock
        self._registry = registry
        self._session = session
        self._open: set[str] = set()
        self._waiting: set[Event] = set()
        self.peer = peer
        self.status: Result | None = None
        """The latest outcome of the state read that follows each `capabilities`."""

    def send(self, call: str) -> bool:
        return self._session.send(self._session.socket_fence, call)

    def receive(self, control: Mapping[str, object], raw: str) -> None:
        """`raw` is the text as it came, because a second JSON round trip hides members."""
        match control["type"]:
            case "capabilities":
                tools = control["tools"]
                assert isinstance(tools, list)
                before = self.peer
                self.peer = Peer(
                    before.admission, before.sid, before.negotiated, frozenset(tools), ALLOWED
                )
                self.ask(STATUS.name, "{}", STATUS_MS)
            case "result" if self._registry.complete(self.peer, raw):
                for identifier in tuple(self._open):
                    self._collect(identifier)
                for settled in self._waiting:
                    settled.set()
            case _:
                pass  # No jobs here. A foreign or late result settles nothing.

    def ask(self, name: str, args: str, ttl_ms: int) -> Ticket | Result:
        """Pre: `args` is the original argument text. Refusals reach neither ledger nor device.

        The device gets the ttl as it is. That our own deadline is never earlier than the
        device's is the registry's promise, so nothing is added here.
        """
        registry = self._registry
        for identifier in tuple(self._open):
            self._collect(identifier)
        ticket = registry.reserve(self.peer, name, args, ttl_ms, self._session.check)
        if isinstance(ticket, Ticket) and registry.dispatch(self.peer, ticket.id):
            self._open.add(ticket.id)
        return ticket

    def _collect(self, identifier: str) -> None:
        result = self._registry.poll(self.peer, identifier)
        if result.status is not Code.PENDING:
            self._open.discard(identifier)
            self.status = result

    def can(self, name: str) -> bool:
        needed = {name, STATUS.name}
        return "tools" in self.peer.negotiated and needed <= self.peer.advertised & ALLOWED

    async def state(self) -> State | None:
        result = await self._read(STATUS.name)
        if result.status is not Code.OK or result.data is None:
            return None
        return State(**loads(result.data))

    async def set_volume(self, level: int) -> int | None:
        result = await self._answer(VOLUME.name, dumps({"level": level}))
        if result.status is not Code.OK:
            return None
        return int(loads(result.data)["level"]) if result.data else level

    async def hearing(self) -> Hearing | None:
        """None if the robot did not say."""
        result = await self._read(AUDIO_GET.name)
        if result.status is not Code.OK or result.data is None:
            return None
        return hearing(loads(result.data))

    async def tune(self, revision: int, change: tuple[str, int] | None) -> Tuned | Code:
        """One new value, or all those of the image. A code if the robot did not confirm it."""
        what: dict[str, object] = {"factory": True}
        if change is not None:
            what = {"name": change[0], "value": change[1]}
        result = await self._answer(AUDIO_SET.name, dumps(what | {"revision": revision}))
        if result.status is not Code.OK or result.data is None:
            return result.refusal or result.status
        return Tuned(loads(result.data)["waits"])

    async def _read(self, name: str) -> Result:
        """It also settles a change whose outcome nobody knows, or the next one would be BUSY."""
        changes = self._registry.unresolved(self.peer).items()
        return await self._answer(name, "{}", next((id for id, by in changes if by == name), None))

    async def _answer(self, name: str, args: str, readback_for: str | None = None) -> Result:
        """The outcome of one call, at its deadline at the latest."""
        registry = self._registry
        ticket = registry.reserve(
            self.peer, name, args, SPOKEN_MS, self._session.check, readback_for=readback_for
        )
        if isinstance(ticket, Result):
            return ticket
        registry.dispatch(self.peer, ticket.id)
        settled = Event()
        self._waiting.add(settled)
        try:
            async with TaskGroup() as group:
                # The registry closes a call one millisecond after its ttl.
                timer = group.create_task(self._expire(ticket.deadline_ms + 1, settled))
                while (result := registry.poll(self.peer, ticket.id)).status is Code.PENDING:
                    await settled.wait()
                    settled.clear()
                timer.cancel()
        finally:
            self._waiting.discard(settled)
        return result

    async def _expire(self, at_ms: int, settled: Event) -> None:
        await wait_until(self._clock, at_ms * 1_000)
        settled.set()
