"""How fast the robot speaks in this conversation. The package contract states the rules."""

from mikrobi.dialogue.phrases import POLITE, Words, clauses, folded, phrases
from mikrobi.providers.tts.text import Style

# For a tale, on top of the voice's own rate. The robot of the family has -20 on a voice of +8.
TALE = Style(-12, 1_500)
RATE_STEP, PAUSE_STEP = 10, 500
RATE_REACH, PAUSE_REACH = 30, 1_500

_RATES = {**dict.fromkeys(("lassabban", "lassabbra", "lassits"), -1)}
_RATES |= dict.fromkeys(("gyorsabban", "gyorsabbra", "gyorsits"), 1)
_LONGER = phrases("hosszabb szünetekkel", "hosszabb szüneteket", "több szünettel")
_SHORTER = phrases("rövidebb szünetekkel", "rövidebb szüneteket", "kevesebb szünettel")
_NORMAL = phrases(
    "normál tempóban", "normál tempóval", "rendes tempóban", "eredeti tempóban",
    "normál sebességgel",
)  # fmt: skip
_NORMALLY = phrases("normálisan", "rendesen")  # Only with a verb: "beszélj rendesen".
_POLITE = frozenset(word for phrase in POLITE for word in phrase)
_DEGREE = frozenset(folded("egy kicsit picit sokkal még valamivel csak jóval el megint újra ismét"))
_SPEAK = frozenset(
    folded(
        "beszélj beszéljél beszélnél beszélni mesélj meséljél meséld mesélnél mesélni tarts "
        "tartsál válts tudnál lehetne most"
    )
)
# Together with these it is about one thing that is said again or gone on with.
_SAY = _SPEAK | frozenset(folded("mondd mondjad mondjál mondanád mondani olvasd folytasd"))
# After "lassabban". Another word makes it a sentence about somebody: "gyorsabban fut".
_AFTER = _SAY | _DEGREE | _POLITE | frozenset(folded("a az és de mert mesét tovább nekem nekünk"))
_BETWEEN = _DEGREE | frozenset(folded("a mesét nekem nekünk tovább"))
_NOT = frozenset(folded("ne nem se sem"))
_ASKS = frozenset(folded("hogy hogyan miért ki mi melyik mikor mennyivel"))
# "Gyorsabban beszélni nehéz" asks for nothing without one of these.
_CAN = frozenset(folded("tudnál tudsz lehetne kérlek"))
_INFINITIVES = frozenset(folded("beszélni mesélni mondani"))

SLOWER = ("Rendben, lassabban beszélek.", "Jó, lassítok.")
FASTER = ("Rendben, gyorsabban beszélek.", "Jó, gyorsítok.")
LONGER = ("Rendben, hosszabb szüneteket tartok.",)
SHORTER = ("Rendben, rövidebb szüneteket tartok.",)
NORMAL = ("Rendben, a szokásos tempómban beszélek.",)
LIMIT = ("Ennél jobban már nem tudok változtatni rajta.",)


def _find(spoken: Words, choices: frozenset[Words]) -> int:
    """Where one of them starts, or -1."""
    return next(
        (
            at
            for at in range(len(spoken))
            for choice in choices
            if spoken[at : at + len(choice)] == choice
        ),
        -1,
    )


def _split(spoken: Words) -> tuple[Words, Words, Words]:
    """Before the wish, the wish, after it. Without a wish the last two are empty."""
    for choices, size in ((_LONGER, 2), (_SHORTER, 2), (_NORMAL, 2), (_NORMALLY, 1)):
        if (at := _find(spoken, choices)) >= 0:
            return spoken[:at], spoken[at : at + size], spoken[at + size :]
    at = next((at for at, word in enumerate(spoken) if word in _RATES), len(spoken))
    return spoken[:at], spoken[at : at + 1], spoken[at + 1 :]


def _bare(spoken: Words) -> bool:
    before, wish, after = _split(spoken)
    if wish in _NORMALLY and not _SPEAK & {*before, *after}:
        return False
    return bool(wish) and {*before, *after} <= _SPEAK | _DEGREE | _POLITE | {"es", "de", "a"}


def _wishes(spoken: Words) -> bool:
    """A verb of speaking beside it, with little between them: "mesélj egy mesét lassabban"."""
    before, wish, after = _split(spoken)
    if not wish or (after and after[0] not in _AFTER) or _ASKS & set(before):
        return False
    if _INFINITIVES & set(spoken) and not _CAN & set(spoken):
        return False
    while before and before[-1] in _BETWEEN:
        before = before[:-1]
    if before and before[-1] in _SAY:
        return not (len(before) > 1 and before[-2] in _NOT)
    return bool(after) and after[0] in _SAY and not (before and before[-1] in _NOT)


def only_tempo(text: str) -> bool:
    """The whole request is about the tempo, so there is nothing else to answer."""
    spoken = clauses(text)
    polite = _POLITE | {"jo", "na"}
    return any(map(_bare, spoken)) and all(_bare(part) or set(part) <= polite for part in spoken)


def without_tempo(spoken: Words) -> Words:
    """What is left of "folytasd egy kicsit lassabban". Pre: it is one request."""
    before, wish, after = _split(spoken)
    if wish:
        while before and before[-1] in _DEGREE:
            before = before[:-1]
    return before + after


class Tempo:
    """What was changed by voice. It ends with the conversation."""

    def __init__(self) -> None:
        self._rate = self._pause = 0

    def end(self) -> None:
        self._rate = self._pause = 0

    def style(self, *, tale: bool, slower: bool = False) -> Style:
        """`slower` is for one answer that is said again, and changes nothing."""
        rate = max(-RATE_REACH, self._rate - 2 * RATE_STEP) if slower else self._rate
        if not tale:
            return Style(rate)
        return Style(TALE.rate + rate, TALE.pause_ms + self._pause)

    def adjust(self, text: str, *, playing: bool = False) -> tuple[str, ...]:
        """Do what `text` asks, and return how to confirm it. Empty if it asks nothing.

        In a game a bare "gyorsabban" is an answer, so there it needs a verb.
        """
        for spoken in clauses(text):
            if _wishes(spoken) or (_bare(spoken) and not playing):
                return self._change(spoken)
        return ()

    def _change(self, spoken: Words) -> tuple[str, ...]:
        before, wish, _ = _split(spoken)
        if wish in _NORMAL | _NORMALLY:
            self.end()
            return NORMAL
        said: tuple[str, ...]
        steps = 2 if {"sokkal", "joval"} & set(before) else 1
        old = self._rate, self._pause
        if wish in _LONGER or wish in _SHORTER:
            step = PAUSE_STEP * steps * (1 if wish in _LONGER else -1)
            self._pause = max(-PAUSE_REACH, min(PAUSE_REACH, self._pause + step))
            said = LONGER if step > 0 else SHORTER
        else:
            step = RATE_STEP * steps * _RATES[wish[0]]
            self._rate = max(-RATE_REACH, min(RATE_REACH, self._rate + step))
            said = SLOWER if step < 0 else FASTER
        return LIMIT if (self._rate, self._pause) == old else said
