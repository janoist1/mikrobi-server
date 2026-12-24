"""The two spoken orders to the memory. No model decides about them."""

from collections.abc import Callable, Coroutine
from enum import StrEnum
from typing import Any

from mikrobi.media.endpoint.hungarian import DEFAULT_NAMES
from mikrobi.memory.context.family import Context, Forgotten, Rejected
from mikrobi.memory.context.statements import folded, states
from mikrobi.storage.store import StorageError


class Order(StrEnum):
    REMEMBER = "remember"
    FORGET = "forget"


# The verb, its particles, and the order. "Ne felejtsd el, hogy ..." starts with none of them.
VERBS = {
    "jegyezd": (("meg", "fel"), Order.REMEMBER),
    "jegyezzed": (("meg", "fel"), Order.REMEMBER),
    "felejtsd": (("el",), Order.FORGET),
    "felejtsed": (("el",), Order.FORGET),
}
POLITE = frozenset(folded("kérlek légyszi légyszíves légy szíves szépen azt magadnak")) | {""}
AROUND = POLITE | frozenset(
    folded(
        " ".join(DEFAULT_NAMES) + " figyelj figyi hé hej halló hallod szia sziasztok helló te na "
        "jó jól akkor oké rendben és most már csak hát nyugodtan inkább nekem"
    )
)
# "Jegyezd meg, hogy mit mondtam" has nothing to remember in it.
ASKS = frozenset(folded("mit ki kit hol hova honnan miért mikor hogyan hogy milyen melyik mennyi"))

HOW = {
    Order.REMEMBER: "Így mondd: jegyezd meg, hogy szeretem az almát.",
    Order.FORGET: "Így mondd: felejtsd el, hogy szeretem az almát.",
}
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
    Forgotten.UNKNOWN: "Ezt nem találtam meg, ezért nem töröltem semmit. Egy egész napot egy "
    "felnőtt tud törölni a gépen.",
    Forgotten.UNCLEAR: "Többre is gondolhatsz, mondd el pontosabban, mit felejtsek el.",
}


def order(text: str) -> tuple[Order, str] | None:
    """The order and what it is about, as it was said, or "" if that is not clear.

    None for whatever does not start with one of the verbs. It is a question like any other.
    """
    tokens = text.split()
    keys = ["".join(folded(token)) for token in tokens]

    def skip(at: int, words: frozenset[str]) -> int:
        while at < len(keys) and keys[at] in words:
            at += 1
        return at

    verb = skip(0, AROUND)
    if verb == len(keys) or keys[verb] not in VERBS:
        return None
    particles, kind = VERBS[keys[verb]]
    particle = skip(verb + 1, AROUND)
    if keys[particle : particle + 1] == [] or keys[particle] not in particles:
        return kind, ""
    that = skip(particle + 1, AROUND)
    if keys[that : that + 1] == ["hogy"]:
        start = that + 1
        clear = kind is Order.FORGET or keys[start : start + 1] != [] and keys[start] not in ASKS
    else:
        start = skip(particle + 1, POLITE)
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
                return f"Megjegyeztem: {text}." if new else "Ezt már tudom."
            return FORGOTTEN[await context.forget(about, forgot)]
        except Rejected as error:
            return REJECTED[error.reason]
        except StorageError:
            return FAILED[kind]

    def command(text: str) -> Coroutine[Any, Any, str] | None:
        found = order(text)
        return None if found is None else obey(*found)

    return command
