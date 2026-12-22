"""J1–J3. One durable job and its independent per-direction send state."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field

from tests.pr_016.models import Key, Scope


@dataclass(frozen=True)
class Update:
    revision: int
    state: str
    progress: int
    reason: str | None = None


@dataclass(frozen=True)
class Reply:
    outcome: str
    ack: bool = False


@dataclass
class Job:
    key: Key
    intent: Update | None = None
    checkpoint: Update | None = None
    conflict: bool = False
    resolved: bool = False
    outbox: Outbox = field(init=False)

    def __post_init__(self) -> None:
        self.outbox = Outbox(self.key)

    def restart(self) -> Job:
        return deepcopy(self)

    def assign(self, update: Update) -> None:
        self.intent = update
        self.checkpoint = None
        self.conflict = self.resolved = False

    def readback(self) -> Reply:
        self.conflict = True
        self.resolved = False
        return Reply("readback")

    def resolve(self, actor: Scope, method: str, identifier: str) -> str:
        """Only authoritative status readback allows republishing after conflict."""
        if not self.key.permits(actor, identifier) or method != "job.status" or not self.conflict:
            return "ignored"
        if not self.intent or self.intent.revision == 2**32 - 1:
            return "new-id"
        self.resolved = True
        return "revision+1"

    def can_publish(self, revision: int) -> bool:
        if not self.intent or not self.conflict:
            return True
        return self.resolved and revision == self.intent.revision + 1

    def queue(self, sender: str, update: Update) -> str:
        if sender == "S" and not self.can_publish(update.revision):
            return "conflict"
        return self.outbox.queue(sender, update)

    def receive(self, actor: Scope, identifier: str, sender: str, update: Update) -> Reply:
        if not self.key.permits(actor, identifier):
            return Reply("denied")
        if not 0 <= update.revision < 2**32:
            return Reply("invalid")
        if self.intent and update.revision < self.intent.revision:
            return Reply("stale")
        self.outbox.retire_older(update.revision)
        if not self.intent or update.revision > self.intent.revision:
            if sender == "D":
                return self.readback()
            if not self.can_publish(update.revision):
                return Reply("conflict")
            self.assign(update)
            return Reply("stored", True)
        prior = self.intent if sender == "S" else self.checkpoint
        if prior == update:
            return Reply("duplicate", True)
        if sender == "S":
            self.conflict = True
            self.resolved = False
            return Reply("conflict")
        if prior and prior.state in ("done", "failed", "cancelled"):
            return self.readback()
        if prior and update.progress < prior.progress:
            return self.readback()
        self.checkpoint = update
        return Reply("stored", True)


@dataclass
class Outbox:
    """One outstanding report per sender. Latest also holds a coalesced successor."""

    key: Key
    sid: str = "s1"
    latest: dict[str, Update] = field(default_factory=dict)
    outstanding: dict[str, Update] = field(default_factory=dict)

    def retire_older(self, revision: int) -> None:
        """A superseded report may never get an ack, even on a healthy socket."""
        for sender in ("S", "D"):
            if sender in self.latest and self.latest[sender].revision < revision:
                del self.latest[sender]
                self.outstanding.pop(sender, None)

    def queue(self, sender: str, update: Update) -> str:
        self.retire_older(update.revision)
        self.latest[sender] = update
        if sender in self.outstanding:
            return "waiting"
        self.outstanding[sender] = update
        return "sent"

    def reconnect(self, sid: str) -> dict[str, int]:
        self.sid = sid
        self.outstanding = self.latest.copy()
        return {s: u.progress for s, u in self.outstanding.items()}

    def ack(self, actor: Scope, identifier: str, sender: str, revision: int, sid: str) -> str:
        if not self.key.permits(actor, identifier):
            return "denied"
        peer = "D" if sender == "S" else "S"
        flight = self.outstanding.get(peer)
        if sid != self.sid or not flight or flight.revision != revision:
            return "ignored"
        del self.outstanding[peer]
        if self.latest[peer] != flight:
            return self.queue(peer, self.latest[peer])
        return "acked"
