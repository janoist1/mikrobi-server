"""What each household asked the robots to remember, and the notes on its days (SV-060).

The notes are made while nobody talks: no turn runs, and QUIET_US have passed since the last one of
any robot and since the start. A request that runs already is not cut off when somebody begins, because it would be paid
and lost. It has its own connection, so no answer waits for it.

Events, with fixed words only: digest_made, and digest_failed with the name of the error.
"""

from collections.abc import Callable, Mapping

from mikrobi.memory.asked.asked import Asked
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

    def of(self, household: str) -> Context | None:
        """None if nothing is stored."""
        return self._contexts.get(household)

    def follow(self, gone: Callable[[Place], None]) -> None:
        """`gone` is called when something of that robot was deleted."""
        for context in self._contexts.values():
            context.gone = gone

    def spoken(self) -> None:
        self._spoken_at = self._clock.now

    async def settled(self) -> None:
        """Every deletion that a cancelled turn began is over."""
        for context in self._contexts.values():
            await context.settled()

    async def digest(self, ask: Ask | None, talking: Callable[[], bool]) -> None:
        """Until cancelled. Without `ask`, as with the doubles, no day is ever digested.

        `talking` tells whether a turn of any robot is running, such as a long tale.
        """
        while ask is not None and self._contexts:
            if not await self._digest_one(ask, talking):
                await self._clock.delay(LOOK_US)

    async def _quiet(self, talking: Callable[[], bool]) -> None:
        while True:
            if talking():
                self.spoken()
            if self._clock.now >= (quiet := self._spoken_at + QUIET_US):
                return
            await wait_until(self._clock, quiet)

    async def _digest_one(self, ask: Ask, talking: Callable[[], bool]) -> bool:
        for context in self._contexts.values():
            await self._quiet(talking)
            try:
                if await context.digest(ask):
                    report("digest_made")
                    return True
            except Refused:
                return False
            except Exception as error:
                report("digest_failed", error=error_name(type(error)))
        return False


async def families(
    clock: Clock,
    store: Store | None,
    memories: Mapping[Place, Memory],
    asked: Mapping[str, Asked],
) -> Families:
    """Read before the first connection, so that no turn waits."""
    contexts: dict[str, Context] = {}
    if store is not None:
        for household in sorted({place.household for place in memories}):
            ours = {place: memories[place] for place in memories if place.household == household}
            contexts[household] = await known(store, household, ours, asked[household])
    return Families(clock, contexts)
