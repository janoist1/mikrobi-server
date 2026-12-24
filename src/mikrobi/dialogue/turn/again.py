"""Say it again: the last answer as it was heard, without the model (SV-075)."""

from dataclasses import dataclass

from mikrobi.dialogue.turn.history import Spoken
from mikrobi.language import pack
from mikrobi.language.request import is_request
from mikrobi.language.text import folded, without

TAIL = 400  # Characters of a tale, about half a minute. A part of it can take four minutes.


def asks_again(text: str) -> bool:
    """The whole request is this one. To ask for one word of the answer again is a question."""
    extra = pack.requests.BESIDE_AGAIN | pack.requests.LOUDNESS
    return is_request(without(folded(text), extra), pack.requests.SAY_AGAIN)


def slower(text: str) -> bool:
    return pack.requests.SLOWER in folded(text)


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
        self.last: Spoken | None = None
        """Whatever was said last, a phrase of ours included."""

    def question(self) -> tuple[str, bool]:
        """The last sentence of what was said last, if it asks something, and whether it ends a
        tale. Empty if nobody heard its end."""
        if self.last is None or self.last.interrupted:
            return "", False
        said = self.last.text.rstrip(' "”»)')
        if not said.endswith("?"):
            return "", False
        start = max(said.rfind(mark, 0, -1) for mark in ".!?…")
        return said[start + 1 :], any(a.tale for a in self._said if a.spoken is self.last)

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
