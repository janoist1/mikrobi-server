"""Synthetic peers, one clock and a fake device writer that only records what it is given."""

from collections.abc import Callable
from json import dumps, loads
from typing import Any

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Board, DemoPrincipal, Scope, SimPrincipal
from mikrobi.tools.registry.methods import STATUS, VOLUME
from mikrobi.tools.registry.registry import Registry
from mikrobi.tools.registry.types import Code, Peer, Result, Ticket

TOOLS = frozenset({"tools"})
METHODS = frozenset({"status", "volume"})
OWNER = Scope("p1", "d1", "h1", 1)
ARGS = '{"level":25}'
TTL = 10


def peer(
    scope: Scope = OWNER, sid: str = "s1", kind: type[Any] = SimPrincipal, **changes: Any
) -> Peer:
    features = changes.pop("features", TOOLS)
    principal = DemoPrincipal() if kind is DemoPrincipal else kind(scope, features)
    fields = dict(negotiated=TOOLS, advertised=METHODS, allowed=METHODS) | changes
    return Peer(Admission(principal), sid, **fields)


class World:
    def __init__(self, *peers: Peer) -> None:
        self.now = 0
        self.home = peers[0] if peers else peer()
        self.online = {p.admission for p in peers or (self.home,)}
        self.sent: list[tuple[Peer, dict[str, Any]]] = []
        self.live = True
        self.on_send: Callable[[], bool] = lambda: True
        self.registry = Registry(
            Board.SIM,
            "r",
            [STATUS, VOLUME],
            send=self._send,
            current=self.online.__contains__,
            now_ms=lambda: self.now,
        )

    def _send(self, to: Peer, call: str) -> bool:
        self.sent.append((to, loads(call)))
        return self.on_send()

    def reconnect(self, new: Peer) -> None:
        self.online.discard(self.home.admission)
        self.online.add(new.admission)
        self.home = new

    def try_reserve(
        self, name: str = "volume", args: str | None = None, **options: Any
    ) -> Ticket | Result:
        args = args if args is not None else ARGS if name == "volume" else "{}"
        by = options.pop("by", self.home)
        ttl = options.pop("ttl", TTL)
        live = options.pop("live", lambda: self.live)
        return self.registry.reserve(by, name, args, ttl, live, **options)

    def reserve(self, name: str = "volume", args: str | None = None, **options: Any) -> str:
        ticket = self.try_reserve(name, args, **options)
        assert isinstance(ticket, Ticket), ticket
        return ticket.id

    def start(self, name: str = "volume", **options: Any) -> str:
        identifier = self.reserve(name, **options)
        assert self.registry.dispatch(options.get("by", self.home), identifier)
        return identifier

    def answer(self, identifier: str, *, by: Peer | None = None, **members: object) -> bool:
        by = by or self.home
        envelope = dict(type="result", v=1, sid=by.sid, id=identifier, status="ok")
        return self.registry.complete(by, dumps(envelope | members))

    def retry(
        self,
        identifier: str,
        *,
        name: str = "volume",
        args: str = ARGS,
        ttl_ms: int = TTL,
        by: Peer | None = None,
    ) -> Result:
        return self.registry.retry(by or self.home, identifier, name, args, ttl_ms)

    def status(self, identifier: str) -> Code:
        return self.retry(identifier).status
