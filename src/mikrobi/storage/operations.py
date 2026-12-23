"""Durable ids for effects outside this process. The package contract states the rules."""

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256

from mikrobi.identity.principals import Redacted
from mikrobi.storage.store import Place, Rows, Store


class Outcome(StrEnum):
    DONE = "done"
    NOT_DONE = "not_done"
    UNCERTAIN = "uncertain"
    """It may have happened. Only a readback can tell."""


@dataclass(frozen=True, slots=True, repr=False)
class Operation(Redacted):
    outcome: Outcome
    result: str
    fresh: bool
    """This caller, and nobody else ever, starts the effect."""


async def begin(store: Store, place: Place, id: str, request: str) -> Operation:
    """Record the intent, or tell what is known of it. ValueError if the id has another request."""
    digest = sha256(request.encode()).hexdigest()

    def work(rows: Rows) -> Operation:
        found = rows.select("operations", "request, outcome, result", "id = ?", id)
        if not found:
            uncertain = Outcome.UNCERTAIN
            rows.insert("operations", id=id, request=digest, outcome=uncertain, result="")
            return Operation(uncertain, "", True)
        ((known, outcome, result),) = found
        if known != digest:
            raise ValueError("the id belongs to another request")
        return Operation(Outcome(str(outcome)), str(result), False)

    return await store.run(place, work)


async def settle(store: Store, place: Place, id: str, outcome: Outcome, result: str = "") -> None:
    """Pre: begun, and `outcome` is known for sure. The same again changes nothing."""
    if outcome is Outcome.UNCERTAIN:
        raise ValueError("uncertain is no settlement")
    row = {"outcome": outcome, "result": result}

    def work(rows: Rows) -> None:
        if rows.update("operations", {**row}, "id = ? AND outcome = ?", id, Outcome.UNCERTAIN):
            return
        if rows.select("operations", "outcome, result", "id = ?", id) != [(outcome, result)]:
            raise ValueError("unknown, or settled otherwise")

    await store.run(place, work)
