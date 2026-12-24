"""What each household asked the robots to remember, and the notes on its days (SV-060).

The notes are made while nobody talks: QUIET_US after the last words of any robot, and after the
start. A request that runs already is not cut off when somebody begins, because it would be paid
and lost. It has its own connection, so no answer waits for it.

Events, with fixed words only: digest_made, and digest_failed with the name of the error.
"""

from collections.abc import Mapping

from mikrobi.identity.principals import Scope
from mikrobi.memory.context.digest import Ask, Refused
from mikrobi.memory.context.family import Context, known
from mikrobi.memory.history.memory import Memory
from mikrobi.runtime.diagnostics import error_name, report
from mikrobi.sessions.core.ports import Clock, wait_until
from mikrobi.storage.store import Place, Store

QUIET_US = 60_000_000
# After a failure, or if no day is due.
LOOK_US = 600_000_000


class Families:
    def __init__(self, clock: Clock, contexts: Mapping[str, Context]) -> None:
        self._clock = clock
        self._contexts = contexts
        self._spoken_at = clock.now

    def of(self, scope: Scope) -> Context | None:
        """None if nothing is stored."""
        return self._contexts.get(scope.household)

    def spoken(self) -> None:
        self._spoken_at = self._clock.now

    async def digest(self, ask: Ask | None) -> None:
        """Until cancelled. Without `ask`, as with the doubles, no day is ever digested."""
        while ask is not None and self._contexts:
            while self._clock.now < (quiet := self._spoken_at + QUIET_US):
                await wait_until(self._clock, quiet)
            if not await self._digest_one(ask):
                await self._clock.delay(LOOK_US)

    async def _digest_one(self, ask: Ask) -> bool:
        for context in self._contexts.values():
            try:
                if await context.digest(ask):
                    report("digest_made")
                    return True
            except Refused:
                return False
            except Exception as error:
                report("digest_failed", error=error_name(type(error)))
        return False


async def families(clock: Clock, store: Store | None, memories: Mapping[Place, Memory]) -> Families:
    """Read before the first connection, so that no turn waits."""
    contexts: dict[str, Context] = {}
    if store is not None:
        for household in sorted({place.household for place in memories}):
            ours = {place: memories[place] for place in memories if place.household == household}
            contexts[household] = await known(store, household, ours)
    return Families(clock, contexts)
