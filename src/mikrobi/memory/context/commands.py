"""The two spoken orders to the memory. No model decides about them."""

from collections.abc import Callable, Coroutine
from enum import StrEnum
from typing import Any

from mikrobi.language import pack
from mikrobi.language.text import folded
from mikrobi.memory.context.family import Context, Forgotten, Rejected
from mikrobi.memory.context.statements import states
from mikrobi.storage.store import StorageError


class Order(StrEnum):
    REMEMBER = "remember"
    FORGET = "forget"


VERBS = {
    verb: (particles, kind)
    for kind, verbs in (
        (Order.REMEMBER, pack.memory.REMEMBER),
        (Order.FORGET, pack.memory.FORGET),
    )
    for verb, particles in verbs.items()
}

HOW = {
    Order.REMEMBER: pack.memory.HOW_TO_REMEMBER,
    Order.FORGET: pack.memory.HOW_TO_FORGET,
}
FAILED = {
    Order.REMEMBER: pack.memory.NOT_REMEMBERED,
    Order.FORGET: pack.memory.NOT_FORGOTTEN,
}
REJECTED = {"FULL": pack.memory.FULL, "LONG": pack.memory.TOO_LONG}
FORGOTTEN = {
    Forgotten.DONE: pack.memory.FORGOTTEN,
    Forgotten.UNKNOWN: pack.memory.NOT_FOUND,
    Forgotten.UNCLEAR: pack.memory.UNCLEAR,
}


def order(text: str) -> tuple[Order, str] | None:
    """The order and what it is about, as it was said, or "" if that is not clear.

    None for whatever does not start with one of the verbs. It is a question like any other.
    """
    tokens = text.split()
    keys = ["".join(folded(token)) for token in tokens]

    def skip(at: int, words: frozenset[str]) -> int:
        """Past these, and past marks that stand alone."""
        while at < len(keys) and (not keys[at] or keys[at] in words):
            at += 1
        return at

    verb = skip(0, pack.memory.AROUND)
    if verb == len(keys) or keys[verb] not in VERBS:
        return None
    particles, kind = VERBS[keys[verb]]
    particle = skip(verb + 1, pack.memory.AROUND)
    if keys[particle : particle + 1] == [] or keys[particle] not in particles:
        return kind, ""
    that = skip(particle + 1, pack.memory.AROUND)
    if keys[that : that + 1] == [pack.memory.THAT]:
        start = that + 1
        clear = (
            kind is Order.FORGET
            or keys[start : start + 1] != []
            and keys[start] not in pack.memory.ASKS
        )
    else:
        start = skip(particle + 1, pack.memory.POLITE)
        clear = states(" ".join(tokens[start:]))
    about = " ".join(tokens[start:])
    return kind, about if clear and folded(about) else ""


def commands(
    context: Context, forgot: Callable[[], None]
) -> Callable[[str], Coroutine[Any, Any, str] | None]:
    """`forgot` is called whenever something may be gone, so that the conversation drops it too.

    That can be after the turn has been cancelled, and more than once.
    """

    async def obey(kind: Order, about: str) -> str:
        if not about:
            return HOW[kind]
        try:
            if kind is Order.REMEMBER:
                new, text = await context.add(about)
                return pack.memory.remembered(text) if new else pack.memory.KNOWN
            return FORGOTTEN[await context.forget(about, forgot)]
        except Rejected as error:
            return REJECTED[error.reason]
        except StorageError:
            return FAILED[kind]

    def command(text: str) -> Coroutine[Any, Any, str] | None:
        found = order(text)
        return None if found is None else obey(*found)

    return command
