"""J1–J3. One durable job and its independent per-direction send state."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field

from tests.pr_016.models import Key, Scope
from tools.schema.validator import Object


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
    next_revision: int | None = None
    outbox: Outbox = field(init=False)

    def __post_init__(self) -> None:
        self.outbox = Outbox(self.key)

    def restart(self) -> Job:
        return deepcopy(self)

    def assign(self, update: Update) -> None:
        self.intent = update
        self.checkpoint = None
        self.conflict = False
        self.next_revision = None

    def readback(self) -> Reply:
        self.conflict = True
        self.next_revision = None
        return Reply("readback")

    def advance(self, ms: int, bound_ms: int) -> str:
        """Only a live S flight has a readback deadline. Fire once per send."""
        if "S" not in self.outbox.outstanding or self.outbox.elapsed_ms >= bound_ms:
            return "ignored"
        self.outbox.elapsed_ms += ms
        if self.outbox.elapsed_ms < bound_ms:
            return "waiting"
        return self.readback().outcome

    def server_revision(self) -> int:
        """A sent assignment may be newer than the last one D received."""
        published = self.outbox.latest.get("S")
        return max(
            self.intent.revision if self.intent else -1, published.revision if published else -1
        )

    def resolve(
        self,
        actor: Scope,
        method: str,
        identifier: str,
        device_revision: int | None,
        device_content: Object | None = None,
    ) -> str:
        """A matching assignment replaces the missing ack without clearing progress."""
        if not self.key.permits(actor, identifier) or method != "job.status" or not self.conflict:
            return "ignored"
        self.next_revision = None
        highest = self.server_revision()
        if device_revision is not None:
            current = self.outbox.latest.get("S", self.intent)
            if device_content and current == Update(device_revision, **device_content):
                self.outbox.outstanding.pop("S", None)
                self.conflict = False
                return "acked"
            highest = max(highest, device_revision)
        if highest == 2**32 - 1:
            return "new-id"
        self.next_revision = highest + 1
        return "revision+1"

    def can_publish(self, revision: int) -> bool:
        return not self.conflict or revision == self.next_revision

    def queue(self, sender: str, update: Update) -> str:
        if sender == "S" and not self.can_publish(update.revision):
            return "conflict"
        outcome = self.outbox.queue(sender, update)
        if sender == "S" and outcome == "sent":
            # S cannot depend on observing D's receive transition.
            self.conflict = False
            self.next_revision = None
        return outcome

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
            self.next_revision = None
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
    elapsed_ms: int = 0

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
        if sender == "S":
            self.elapsed_ms = 0
        self.outstanding[sender] = update
        return "sent"

    def reconnect(self, sid: str) -> dict[str, int]:
        self.sid = sid
        self.elapsed_ms = 0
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
