"""What was said, in one folder of this server. Without a folder nothing is written.

<data>/                   0700, made if it is missing
  mikrobi.sqlite3         0600, the text of the conversations of every robot of the house,
                          and the solutions of the riddles that each household had

The only event is storage_failed with the fixed word of a StorageError. A server that cannot
open its folder does not start. A write that fails later costs that text and no conversation.
"""

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from addon.v1.house import ZONE, House
from mikrobi.dialogue.turn.again import asks_again
from mikrobi.dialogue.turn.plan import last_tale
from mikrobi.memory.asked.asked import Asked, recorded
from mikrobi.memory.context.commands import order
from mikrobi.memory.history.memory import Memory, remembered
from mikrobi.runtime.diagnostics import report
from mikrobi.sessions.resume.ownership import Owner
from mikrobi.sessions.resume.records import Exchange
from mikrobi.storage.store import Place, StorageError, Store, opened
from mikrobi.tools.robot.speech import find


def failed(reason: str) -> None:
    report("storage_failed", error=reason)


@asynccontextmanager
async def remembering(
    data: Path | None, house: House, utc_ms: Callable[[], int]
) -> AsyncIterator[tuple[Store | None, Mapping[Place, Memory], Mapping[str, Asked]]]:
    """The open store, one Memory for each robot and one Asked for each household.

    They are read before the first connection, so that no turn waits.
    """
    households = dict.fromkeys(robot.household for robot in house.robots)
    if data is None:
        yield None, {}, {household: Asked() for household in households}
        return
    data.mkdir(mode=0o700, exist_ok=True)
    zone, places = ZoneInfo(ZONE), [Place(robot.household, robot.name) for robot in house.robots]
    try:
        async with opened(str(data), failed) as store:
            memories = {
                place: await remembered(store, place, zone, utc_ms, last_tale) for place in places
            }
            yield store, memories, {name: await recorded(store, name) for name in households}
    except StorageError as error:
        failed(error.reason)
        raise


class Kept:
    """The records of one session, whose turns go into the memory as well.

    An order to the memory leaves no text anywhere, or a forgotten fact would live on in it.
    Neither does one about the volume or the battery, or to say something again: a tale can go on
    after it.
    """

    def __init__(self, owner: Owner, memory: Memory, sid: str, spoken: Callable[[], None]) -> None:
        self._owner = owner
        self._memory = memory
        self._sid = sid
        self._turn = 0
        self._spoken = spoken
        self.confirm = owner.confirm
        self.end_conversation = owner.end_conversation
        self.health = owner.health
        self.timing = owner.timing

    def remember(self, turn: int, exchange: Exchange) -> bool:
        """The first call of a turn has only its question, the later ones what was played."""
        self._spoken()
        heard = exchange.heard
        if not heard or order(heard) or find(heard) or asks_again(heard):
            return self._owner.remember(turn, Exchange("", ""))
        if self._owner.open:
            id = f"{self._sid}:{turn}"
            if turn != self._turn:
                self._turn = turn
                self._memory.begin(id, exchange.heard)
            if exchange.spoken and not self._memory.heard(id, exchange.spoken, exchange.beside):
                exchange = Exchange("", "")  # Deleted while it plays, so no reconnect has it.
        return self._owner.remember(turn, exchange)
