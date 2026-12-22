"""The bounded tool registry of the listener. Reads only.

SV-023's ledger lives in memory until SV-025, so no effect may be possible here. The registry
knows one method, `status`, and the household policy allows that one. A mutation is denied
before anything is reserved, whatever a device advertises or a model asks for.
"""

from collections.abc import Callable, Mapping
from secrets import token_hex

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Board
from mikrobi.sessions.core.ports import Clock
from mikrobi.sessions.core.session import Session
from mikrobi.tools.registry.methods import STATUS
from mikrobi.tools.registry.registry import Registry
from mikrobi.tools.registry.types import Code, Peer, Result, Ticket

ALLOWED = frozenset({STATUS.name})
STATUS_MS = 5_000


class Reads:
    """One per listener. It shares the ledger, never a connection's outcome.

    Nobody calls expire(): the ledger keeps a bounded number of reads for each of a few robots.
    """

    def __init__(self, clock: Clock, is_current: Callable[[Admission], bool]) -> None:
        self.desks: dict[Admission, Desk] = {}
        """The open connections."""
        self.registry = Registry(
            Board.SIM,
            token_hex(8),
            (STATUS,),
            send=self._send,
            current=is_current,
            now_ms=lambda: clock.now // 1_000,
        )

    def _send(self, peer: Peer, call: str) -> bool:
        desk = self.desks.get(peer.admission)
        return desk is not None and desk.send(call)

    def open(
        self, session: Session, admission: Admission, sid: str, caps: frozenset[str]
    ) -> "Desk":
        desk = Desk(self, session, Peer(admission, sid, negotiated=caps, allowed=ALLOWED))
        self.desks[admission] = desk
        return desk

    def close(self, desk: "Desk") -> None:
        self.desks.pop(desk.peer.admission, None)


class Desk:
    """One connection's side. `receive` is the adapter's service port: checked controls only."""

    def __init__(self, reads: Reads, session: Session, peer: Peer) -> None:
        self._reads = reads
        self._session = session
        self._open: set[str] = set()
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
            case "result" if self._reads.registry.complete(self.peer, raw):
                for identifier in tuple(self._open):
                    self._collect(identifier)
            case _:
                pass  # No jobs here. A foreign or late result settles nothing.

    def ask(self, name: str, args: str, ttl_ms: int) -> Ticket | Result:
        """Pre: `args` is the original argument text. Refusals reach neither ledger nor device.

        The device gets the ttl as it is. That our own deadline is never earlier than the
        device's is the registry's promise, so nothing is added here.
        """
        registry = self._reads.registry
        for identifier in tuple(self._open):
            self._collect(identifier)
        ticket = registry.reserve(self.peer, name, args, ttl_ms, self._session.check)
        if isinstance(ticket, Ticket) and registry.dispatch(self.peer, ticket.id):
            self._open.add(ticket.id)
        return ticket

    def _collect(self, identifier: str) -> None:
        result = self._reads.registry.poll(self.peer, identifier)
        if result.status is not Code.PENDING:
            self._open.discard(identifier)
            self.status = result
