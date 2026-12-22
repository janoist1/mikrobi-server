"""In-memory reference for E1–E5 and N1. Times are injected ms."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from contracts.services.check import read
from tools.schema.validator import Object, canonical

REGISTRY = read(Path("contracts/services/catalog.json"))["call"]["registry"]


@dataclass(frozen=True)
class Scope:
    household: str
    device: str
    mode: str


@dataclass(frozen=True)
class Key:
    owner: Scope
    id: str

    def permits(self, actor: Scope, identifier: str) -> bool:
        return actor.mode in ("robot", "sim") and actor == self.owner and self.id == identifier


@dataclass(frozen=True)
class Result:
    status: str
    data: str = ""


@dataclass
class Sender:
    """E2. Keys identify a single logical mutation for the lifetime of S."""

    first: dict[Key, int] = field(default_factory=dict)
    readback: set[Key] = field(default_factory=set)

    def send(self, key: Key, now: int, new: bool = False) -> str:
        if new:
            if key in self.first:
                return "blocked"
            self.first[key] = now
        if key not in self.first or key in self.readback:
            return "blocked"
        if now - self.first[key] >= 600000:
            self.readback.add(key)
            return "unknown"
        return "sent"


@dataclass(frozen=True)
class Entry:
    body: str
    deadline: int
    claimed: bool = False
    result: Result | None = None
    retain_until: int = 0


@dataclass
class Ledger:
    records: dict[Key, Entry] = field(default_factory=dict)
    lost: bool = False
    uptime: int = 0

    def call(
        self, actor: Scope, key: Key, body: Object, now: int, refusal: str | None = None
    ) -> Result:
        """E1–E3. Only a fresh authorized mutation can create a reservation."""
        if not key.permits(actor, key.id):
            return Result("denied")
        self.expire(now)
        kind = REGISTRY.get(body["name"])
        if not kind:
            return Result("invalid")
        if kind == "mutation" and self.lost:
            return Result("busy")
        fingerprint = canonical({name: body[name] for name in ("name", "args", "ttl_ms")})
        if entry := self.records.get(key):
            if entry.body != fingerprint:
                return Result("invalid")
            return entry.result or Result("pending")
        if refusal:
            return Result(refusal)
        if kind == "read":
            return Result("read")
        if len(self.records) >= 64:
            return Result("busy")
        self.records[key] = Entry(fingerprint, now + body["ttl_ms"])
        return Result("reserved")

    def claim(self, key: Key, now: int) -> bool:
        """E4. True grants the sole handoff. A claim survives loss of its worker."""
        self.expire(now)
        entry = self.records.get(key)
        if not entry or entry.claimed or entry.result:
            return False
        self.records[key] = replace(entry, claimed=True)
        return True

    def _settle(self, key: Key, result: Result) -> str:
        self.records[key] = replace(
            self.records[key], result=result, retain_until=self.uptime + 900000
        )
        return result.status

    def finish(self, key: Key, result: Result) -> str:
        entry = self.records.get(key)
        if not entry or not entry.claimed or entry.result:
            return "ignored"
        if result.status not in ("ok", "accepted", "failed", "unknown"):
            return "ignored"
        return self._settle(key, result)

    def cancel(self, key: Key) -> str:
        entry = self.records.get(key)
        if not entry or entry.claimed or entry.result:
            return "ignored"
        return self._settle(key, Result("failed"))

    def expire(self, now: int) -> None:
        """E5. Only elapsed terminal retention releases a slot."""
        self.uptime = now
        if now >= 600000:
            self.lost = False
        for key, entry in list(self.records.items()):
            if entry.result:
                if now >= entry.retain_until:
                    del self.records[key]
            elif now >= entry.deadline:
                self._settle(key, Result("unknown" if entry.claimed else "failed"))

    def restart(self, lost: bool = False) -> Ledger:
        if lost or self.lost:
            return Ledger(lost=True)
        recovered = Ledger()
        for key, entry in self.records.items():
            status = entry.result or Result("unknown" if entry.claimed else "failed")
            recovered.records[key] = replace(entry, result=status, retain_until=900000)
        return recovered


@dataclass
class Notices:
    """N1. D tracks its unfinished requests. S deduplicates independently."""

    seen: dict[Key, int] = field(default_factory=dict)
    sockets: dict[Key, str] = field(default_factory=dict)
    ended: set[Key] = field(default_factory=set)
    active: Key | None = None

    def end(self) -> None:
        if self.active:
            self.ended.add(self.active)

    def notify(self, owner: Scope, ref: str, sid: str, now: int) -> str:
        key = Key(owner, ref)
        if key in self.ended or self.sockets.get(key) == sid:
            return "blocked"
        self.sockets[key] = sid
        self.active = key
        if self.seen.get(key, 0) > now:
            return "skip"
        self.seen[key] = now + 86400000
        return "reply"
