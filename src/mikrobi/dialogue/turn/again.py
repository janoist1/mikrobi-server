""" "Mondd még egyszer!": the last answer as it was heard, without the model (SV-075)."""

from dataclasses import dataclass

from mikrobi.dialogue.phrases import folded, is_request, phrases, without
from mikrobi.dialogue.turn.history import Spoken

# Not "mondd el még egyszer", which may want a whole tale, and not a bare "nem értettem", which
# may want other words. The model gets both.
ASKS = phrases(
    "mondd még egyszer", "mondjad még egyszer", "mondd mégegyszer", "mondd újra", "mondd megint",
    "mondanád még egyszer", "ismételd", "ismételd meg", "ismételjed meg", "ismételd meg még egyszer",
    "megismételnéd", "megismételed", "meg tudnád ismételni", "meg tudod ismételni",
    "mit mondtál", "mit mondtál az előbb", "az előbb mit mondtál", "hogy mondtad",
    "nem hallottalak",
)  # fmt: skip
# May stand beside it, and alone they ask for nothing here.
BESIDE = phrases(
    "nem értettem", "nem értettem jól", "nem jól értettem", "nem értem", "nem hallottam",
    "nem hallottam jól", "nem jól hallottam", "nem hallom", "bocsánat", "bocs", "légy szíves",
    "légyszíves", "na", "jó", "és", "de", "azt", "ezt", "amit mondtál", "amit az előbb mondtál",
    "lassabban", "mi", "jaj", "mert", "kérlek szépen",
)  # fmt: skip
_LOUDNESS = phrases(
    "hangosabban", "halkabban", "egy kicsit", "kicsit", "egy picit", "picit", "beszélj",
)  # fmt: skip
AGAIN = "Mondd még egyszer!"
NOTHING = ("Most nincs mit megismételnem. Kérdezz tőlem valamit!",)
TAIL = 400  # Characters of a tale, about half a minute. A part of it can take four minutes.


def asks_again(text: str) -> bool:
    """The whole request is this one. "Mondd még egyszer a nevét" is a question."""
    return is_request(without(folded(text), BESIDE | _LOUDNESS), ASKS)


def slower(text: str) -> bool:
    return "lassabban" in folded(text)


@dataclass(slots=True)
class _Answer:
    spoken: Spoken
    tale: bool
    game: bool = False


class Latest:
    """The latest answer of a conversation of which something was heard."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        """Also what is playing now."""
        self._said: list[_Answer] = []
        self._posed: Spoken | None = None

    def open(self, spoken: Spoken, *, tale: bool = False) -> None:
        """It counts only once it is heard, also if that is reported after a cancel."""
        heard = [answer for answer in self._said if answer.spoken.text]
        self._said = [*heard[-1:], _Answer(spoken, tale)]

    def in_game(self, *, asks: bool) -> None:
        """The answer opened last was a move of the running game. `asks` a new question?"""
        if self._said:
            self._said[-1].game = True
            if asks:
                self._posed = self._said[-1].spoken

    def heard(self, *, playing: bool) -> tuple[str, bool]:
        """The words, and whether they are of a tale. Of a tale only its last sentences.

        After a move of a game it is the reply with the open question, unless something about a
        device was said last: a yes would be for that.
        """
        for answer in reversed(self._said):
            spoken = answer.spoken
            if text := spoken.text:
                if playing and answer.game and self._posed and text == spoken.own:
                    text = self._posed.own or text
                return (spoken.tail(TAIL) if answer.tale else text), answer.tale
        return "", False
