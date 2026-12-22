"""The provider sets that a process can start with, chosen by name.

A set is opened once around all connections, so that it can own a pool and its own end.
It gets the process clock. The parts that it makes per turn get the clock of their session.
PR-023 adds the real one here. Nothing else in this package knows which set runs.

A set that costs money also owns the budget of the process (Trial of SV-018): made once when
the set opens, and charged by the recognizer, gateway and synthesizer that the set gives out.
So a reconnect or a second robot starts no new budget.
"""

from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from addon.speech.doubles import Step, offline
from addon.speech.path import Providers
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Clock

type Open = Callable[[Clock], AbstractAsyncContextManager[Providers]]

QUESTION = "Mesélj egy kicsit a holdról!"
ANSWER = "A hold kerek. Este szépen világít."


def _heard() -> Script:
    """Whatever the robot sends, this is what was said. The text comes when the upload ends."""
    return Script((Event(Kind.FINAL, QUESTION, 1),))


def _answer(prompt: Prompt) -> Iterable[Step]:
    return (ANSWER,)


@asynccontextmanager
async def doubles(clock: Clock) -> AsyncIterator[Providers]:
    """No network, no key, no cost. The same words and the same samples every time."""
    yield offline(clock, _heard, _answer)


SETS: dict[str, Open] = {"doubles": doubles}
