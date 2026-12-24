""" "Mondd még egyszer!": the last answer as it was heard, without the model (SV-075)."""

from mikrobi.dialogue.phrases import folded, is_request, phrases, without
from mikrobi.dialogue.turn.history import Spoken

# Not "mondd el még egyszer", which may want a whole tale, and not a bare "nem értettem", which
# may want other words. The model gets both.
ASKS = phrases(
    "mondd még egyszer", "mondjad még egyszer", "mondd mégegyszer", "mondd újra", "mondd megint",
    "mondanád még egyszer", "ismételd meg", "ismételjed meg", "ismételd meg még egyszer",
    "megismételnéd", "megismételed", "meg tudnád ismételni", "meg tudod ismételni",
    "mit mondtál", "mit mondtál az előbb", "az előbb mit mondtál", "hogy mondtad",
    "nem hallottalak",
)  # fmt: skip
# May stand beside it, and alone they ask for nothing here.
_BESIDE = phrases(
    "nem értettem", "nem értettem jól", "nem jól értettem", "nem értem", "nem hallottam",
    "nem hallottam jól", "nem jól hallottam", "nem hallom", "bocsánat", "bocs", "légy szíves",
    "légyszíves", "na", "jó", "és", "de", "azt", "ezt", "amit mondtál", "amit az előbb mondtál",
    "hangosabban", "halkabban", "lassabban", "egy kicsit", "kicsit", "egy picit", "picit",
    "beszélj",
)  # fmt: skip
AGAIN = "Mondd még egyszer!"
NOTHING = ("Most nincs mit megismételnem. Kérdezz tőlem valamit!",)
TAIL = 400  # Characters of a tale, about half a minute. A part of it can take four minutes.


def asks_again(text: str) -> bool:
    """The whole request is this one. "Mondd még egyszer a nevét" is a question."""
    return is_request(without(folded(text), _BESIDE), ASKS)


def slower(text: str) -> bool:
    return "lassabban" in folded(text)


class Latest:
    """The latest answer of a conversation of which something was heard."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self._said: list[tuple[Spoken, bool]] = []

    def open(self, spoken: Spoken, *, tale: bool = False) -> None:
        """It counts only once it is heard, also if that is reported after a cancel."""
        self._said = [*[said for said in self._said if said[0].text][-1:], (spoken, tale)]

    def heard(self) -> tuple[str, bool]:
        """The words, and whether they are of a tale. Of a tale only its last sentences."""
        for spoken, tale in reversed(self._said):
            if spoken.text:
                return (spoken.tail(TAIL) if tale else spoken.text), tale
        return "", False
