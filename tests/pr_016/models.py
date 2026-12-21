"""Pure in-memory reference for lifecycle E1–E4 and J1–J3. Times are injected ms."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from tools.schema.validator import Object, canonical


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


@dataclass(frozen=True)
class Entry:
    body: str
    deadline: int
    claimed: bool = False
    result: Result | None = None


@dataclass
class Ledger:
    records: dict[Key, Entry] = field(default_factory=dict)

    def call(self, actor: Scope, key: Key, body: Object, now: int) -> Result:
        """E1–E2. Only a fresh authorized key can create a reservation."""
        if not key.permits(actor, key.id):
            return Result("denied")
        fingerprint = canonical({name: body[name] for name in ("name", "args", "ttl_ms")})
        if key not in self.records:
            self.records[key] = Entry(fingerprint, now + body["ttl_ms"])
            return Result("reserved")
        entry = self.records[key]
        if entry.body != fingerprint:
            return Result("invalid")
        self.expire(now)
        return self.records[key].result or Result("pending")

    def claim(self, key: Key, now: int) -> bool:
        """E3. True grants the sole handoff. A claim survives loss of its worker."""
        self.expire(now)
        entry = self.records.get(key)
        if not entry or entry.claimed or entry.result:
            return False
        self.records[key] = replace(entry, claimed=True)
        return True

    def finish(self, key: Key, result: Result) -> None:
        """E4. A late completion cannot replace a durable outcome."""
        entry = self.records.get(key)
        if entry and entry.claimed and not entry.result and result.status != "pending":
            self.records[key] = replace(entry, result=result)

    def interrupt(self, key: Key) -> None:
        entry = self.records.get(key)
        if entry and not entry.result:
            status = "unknown" if entry.claimed else "failed"
            self.records[key] = replace(entry, result=Result(status))

    def expire(self, now: int) -> None:
        for key, entry in self.records.items():
            if now >= entry.deadline:
                self.interrupt(key)

    def restart(self) -> Ledger:
        recovered = Ledger(self.records.copy())
        for key in self.records:
            recovered.interrupt(key)
        return recovered


@dataclass(frozen=True)
class Update:
    revision: int
    state: str
    progress: int
    reason: str | None = None


@dataclass
class Job:
    key: Key
    intent: Update | None = None
    checkpoint: Update | None = None
    acks: frozenset[str] = frozenset()

    def restart(self) -> Job:
        return replace(self)

    def _check(self, actor: Scope, identifier: str, revision: int) -> str | None:
        if not self.key.permits(actor, identifier):
            return "denied"
        if not 0 <= revision < 2**32:
            return "invalid"
        if self.intent and revision < self.intent.revision:
            return "stale"
        return None

    def receive(self, actor: Scope, identifier: str, sender: str, update: Update) -> str:
        """J1–J2. Validate wire shape first. Only S can supersede intent."""
        if error := self._check(actor, identifier, update.revision):
            return error
        if not self.intent or update.revision > self.intent.revision:
            if sender != "S":
                return "readback"
            self.intent = update
            self.checkpoint = None
            self.acks = frozenset()
            return "stored"
        prior = self.intent if sender == "S" else self.checkpoint
        if prior:
            return "duplicate" if prior == update else "readback"
        self.checkpoint = update
        return "stored"

    def ack(self, actor: Scope, identifier: str, sender: str, revision: int) -> str:
        """J3. Only a matching durable peer message can be acknowledged."""
        if error := self._check(actor, identifier, revision):
            return error
        message = self.intent if sender == "D" else self.checkpoint
        if not message or revision != message.revision:
            return "readback"
        if sender in self.acks:
            return "duplicate"
        self.acks |= {sender}
        return "acked"
