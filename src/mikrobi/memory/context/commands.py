"""The two spoken orders to the memory. No model decides about them."""

from collections.abc import Callable, Coroutine
from enum import StrEnum
from typing import Any

from mikrobi.media.endpoint.hungarian import DEFAULT_NAMES
from mikrobi.memory.context.family import Context, Forgotten, Rejected
from mikrobi.memory.context.statements import folded
from mikrobi.storage.store import StorageError


class Order(StrEnum):
    REMEMBER = "remember"
    FORGET = "forget"


VERBS = {
    "jegyezd meg": Order.REMEMBER,
    "jegyezd fel": Order.REMEMBER,
    "jegyezzed meg": Order.REMEMBER,
    "felejtsd el": Order.FORGET,
    "felejtsed el": Order.FORGET,
}
# "Ne" is none of them: "ne felejtsd el, hogy ..." asks for the opposite.
AROUND = frozenset(
    folded(
        " ".join(DEFAULT_NAMES)
        + " kérlek légyszi légyszíves figyelj figyi hé hej halló te na jó akkor oké rendben"
    )
) | {""}

FAILED = {
    Order.REMEMBER: "Most nem sikerült megjegyeznem.",
    Order.FORGET: "Most nem sikerült elfelejtenem.",
}
REJECTED = {
    "FULL": "Ez már nem fér a fejembe, előbb felejtsünk el valamit.",
    "LONG": "Ez túl hosszú nekem, mondd el rövidebben.",
}
FORGOTTEN = {
    Forgotten.DONE: "Rendben, elfelejtettem.",
    Forgotten.UNKNOWN: "Ilyenre nem emlékszem.",
    Forgotten.UNCLEAR: "Többre is gondolhatsz, mondd el pontosabban, mit felejtsek el.",
}


def order(text: str) -> tuple[Order, str] | None:
    """The order and what it is about, as it was said. None for any other question."""
    tokens = text.split()
    keys = ["".join(folded(token)) for token in tokens]

    def skip(at: int) -> int:
        while at < len(keys) and keys[at] in AROUND:
            at += 1
        return at

    verb = skip(0)
    found = VERBS.get(" ".join(keys[verb : verb + 2]))
    that = skip(verb + 2)
    if found is None or keys[that : that + 1] != ["hogy"]:
        return None
    about = " ".join(tokens[that + 1 :])
    return (found, about) if folded(about) else None


def commands(
    context: Context, forgot: Callable[[], None]
) -> Callable[[str], Coroutine[Any, Any, str] | None]:
    """`forgot` is called when something is gone, so that a running conversation drops it too."""

    async def obey(kind: Order, about: str) -> str:
        try:
            if kind is Order.REMEMBER:
                new, text = await context.add(about)
                return f"Megjegyeztem: {text}." if new else "Ezt már tudom."
            result = await context.forget(about)
        except Rejected as error:
            return REJECTED[error.reason]
        except StorageError:
            return FAILED[kind]
        if result is Forgotten.DONE:
            forgot()
        return FORGOTTEN[result]

    def command(text: str) -> Coroutine[Any, Any, str] | None:
        found = order(text)
        return None if found is None else obey(*found)

    return command
