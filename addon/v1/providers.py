"""The provider set that a process starts with.

    --providers doubles              an entry of SETS
    --providers package.module:name  any other Open, imported at the start. This is how
                                     PR-023 brings the real one from its own launcher.

A set is opened once around all connections, so that it can own a pool and its own end.
It gets the process clock. The parts that it makes per turn get the clock of their session.
Nothing else in this package knows which set runs.

A set that costs money makes the one Trial of the process when it opens, and yields it:

    @asynccontextmanager
    async def live(clock: Clock) -> AsyncIterator[Chosen]:
        trial = Trial(clock, turns=..., length_us=..., recognized_us=..., synthesized_chars=...)
        async with pool() as pool:
            yield Chosen(Providers(...), trial)

The set keeps `trial` for its own look at `over`. It wraps nothing: talk.py charges each turn,
the recognized audio and the synthesized text of every connection to it. So a reconnect or a
second robot starts no new budget. What the model costs is bounded by the set's own gateway.
"""

from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from importlib import import_module

from addon.speech.doubles import Step, offline
from addon.speech.path import Providers
from addon.speech.trial import Allowance
from mikrobi.dialogue.prompt import Prompt
from mikrobi.memory.context.digest import Ask
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Clock


@dataclass(frozen=True, slots=True, repr=False)
class Chosen:
    providers: Providers
    trial: Allowance | None
    """None only for a set that costs nothing. It has no default, so that nobody forgets it."""
    digest: Ask | None = None
    """Asks the model for the notes of a day, inside the budget of the set. None makes none, so
    no invented answer of a double ever becomes a memory."""


type Open = Callable[[Clock], AbstractAsyncContextManager[Chosen]]

QUESTION = "Mesélj egy kicsit a holdról!"
ANSWER = "A hold kerek. Este szépen világít."


def _heard() -> Script:
    """Whatever the robot sends, this is what was said. The text comes when the upload ends."""
    return Script((Event(Kind.FINAL, QUESTION, 1),))


def _answer(prompt: Prompt) -> Iterable[Step]:
    return (ANSWER,)


@asynccontextmanager
async def doubles(clock: Clock) -> AsyncIterator[Chosen]:
    """No network, no key, no cost. The same words and the same samples every time."""
    yield Chosen(offline(clock, _heard, _answer), None)


SETS: dict[str, Open] = {"doubles": doubles}


def find(name: str) -> Open:
    """ValueError if there is no such set. The reason is left out, because it may quote."""
    if name in SETS:
        return SETS[name]
    module, colon, attribute = name.partition(":")
    found: Open | None = None
    if colon:
        try:
            found = getattr(import_module(module), attribute, None)
        except Exception:
            found = None
    if not callable(found):
        raise ValueError("no such provider set")
    return found
