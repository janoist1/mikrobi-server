"""How fast the robot speaks in this conversation. The package contract states the rules."""

from mikrobi.language import pack
from mikrobi.language.text import Words, clauses
from mikrobi.providers.tts.text import Style

# For a tale, on top of the voice's own rate. The robot of the family has -20 on a voice of +8.
TALE = Style(-12, 1_500)
RATE_STEP, PAUSE_STEP = 10, 500
RATE_REACH, PAUSE_REACH = 30, 1_500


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
    for choices, size in (
        (pack.tempo.LONGER_PAUSES, 2),
        (pack.tempo.SHORTER_PAUSES, 2),
        (pack.tempo.USUAL, 2),
        (pack.tempo.USUALLY, 1),
    ):
        if (at := _find(spoken, choices)) >= 0:
            return spoken[:at], spoken[at : at + size], spoken[at + size :]
    at = next((at for at, word in enumerate(spoken) if word in pack.tempo.RATES), len(spoken))
    return spoken[:at], spoken[at : at + 1], spoken[at + 1 :]


def _bare(spoken: Words) -> bool:
    before, wish, after = _split(spoken)
    if wish in pack.tempo.USUALLY and not pack.tempo.SPEAK & {*before, *after}:
        return False
    return bool(wish) and {*before, *after} <= pack.tempo.ALONE


def _wishes(spoken: Words) -> bool:
    """A verb of speaking beside it, with little between them: "tell a tale slower"."""
    before, wish, after = _split(spoken)
    if not wish or (after and after[0] not in pack.tempo.AFTER) or pack.tempo.ASKS & set(before):
        return False
    if pack.tempo.INFINITIVES & set(spoken) and not pack.tempo.CAN & set(spoken):
        return False
    while before and before[-1] in pack.tempo.BETWEEN:
        before = before[:-1]
    if before and before[-1] in pack.tempo.SAY:
        return not (len(before) > 1 and before[-2] in pack.words.NOT)
    return (
        bool(after) and after[0] in pack.tempo.SAY and not (before and before[-1] in pack.words.NOT)
    )


def only_tempo(text: str) -> bool:
    """The whole request is about the tempo, so there is nothing else to answer."""
    spoken = clauses(text)
    return any(map(_bare, spoken)) and all(
        _bare(part) or set(part) <= pack.tempo.BESIDE for part in spoken
    )


def without_tempo(spoken: Words) -> Words:
    """What is left of "go on a little slower". Pre: it is one request."""
    before, wish, after = _split(spoken)
    if wish:
        while before and before[-1] in pack.tempo.DEGREE:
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

        In a game a bare "faster" is an answer, so there it needs a verb.
        """
        for spoken in clauses(text):
            if _wishes(spoken) or (_bare(spoken) and not playing):
                return self._change(spoken)
        return ()

    def _change(self, spoken: Words) -> tuple[str, ...]:
        before, wish, _ = _split(spoken)
        if wish in pack.tempo.USUAL | pack.tempo.USUALLY:
            self.end()
            return pack.tempo.NORMAL
        said: tuple[str, ...]
        steps = 2 if pack.tempo.MUCH & set(before) else 1
        old = self._rate, self._pause
        if wish in pack.tempo.LONGER_PAUSES or wish in pack.tempo.SHORTER_PAUSES:
            step = PAUSE_STEP * steps * (1 if wish in pack.tempo.LONGER_PAUSES else -1)
            self._pause = max(-PAUSE_REACH, min(PAUSE_REACH, self._pause + step))
            said = pack.tempo.LONGER if step > 0 else pack.tempo.SHORTER
        else:
            step = RATE_STEP * steps * pack.tempo.RATES[wish[0]]
            self._rate = max(-RATE_REACH, min(RATE_REACH, self._rate + step))
            said = pack.tempo.SLOWER if step < 0 else pack.tempo.FASTER
        return pack.tempo.LIMIT if (self._rate, self._pause) == old else said
