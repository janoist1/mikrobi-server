"""What the talk knows when an upload begins: how long to wait for more words (SV-083).

Known for sure: a running quiz or riddle and its solution, because the model reports both.
Guessed from the words of our latest reply: a riddle without a report, a sum, a question for yes
or no, a tale that ends with a question. Guessed from what the family said: a game of pretend, for
the next PRETEND exchanges. Nobody reports its end. Where nothing fits it is ordinary talk.

A mode gives a situation of the table and two predicates (Mode), never milliseconds.
"""

from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.dialogue.game.tags import Kind as Game
from mikrobi.dialogue.game.tags import Tag
from mikrobi.dialogue.turn.history import History
from mikrobi.dialogue.turn.plan import Modes
from mikrobi.language import pack
from mikrobi.language.request import is_request
from mikrobi.language.text import folded
from mikrobi.media.endpoint.kind import Kind
from mikrobi.media.endpoint.policy import Moment, Situation

PRETEND = 6
LONGEST = 12
"""Words of an answer or an order. With more of them only the end is judged."""
SURE = pack.pauses.GIVE_UP | pack.pauses.HELP | pack.requests.STOPS
SURE |= pack.game.STOPS | pack.pauses.IN_A_GAME
SURE_IN = {
    Situation.QUIZ: SURE,
    Situation.RIDDLE: SURE,
    Situation.TOGETHER: pack.requests.STOPS,
}
"""Nothing in talk, where "I do not know" is often only the start of a sentence."""
COMMANDS = pack.pauses.COMMANDS | pack.requests.SAY_AGAIN


@dataclass(frozen=True, slots=True, repr=False)
class Mode:
    """What a running mode tells about the answer that it waits for. It names no milliseconds."""

    situation: Situation
    complete: Callable[[str], bool]
    """A whole answer or move, right or wrong."""
    right: Callable[[str], bool]
    offers: bool = True
    """A yes can only be for an offer beside the question, such as "shall I help?"."""


def _game(tag: Tag) -> Mode:
    solution = pack.pauses.answer(tag.solution)
    counts = any(word.isdecimal() for word in solution)
    quiz = tag.kind is Game.QUIZ and not counts

    def right(text: str) -> bool:
        return bool(solution) and pack.pauses.answer(text) == solution

    return Mode(
        Situation.QUIZ if quiz else Situation.RIDDLE,
        pack.pauses.is_move,
        right,
        not (pack.pauses.says_yes(tag.solution) or pack.pauses.says_no(tag.solution)),
    )


def moment(modes: Modes, history: History) -> Moment:
    question, tale = modes.latest.question()
    yes_or_no = bool(question) and pack.pauses.asks_yes_or_no(question)
    mode = None if modes.game.open is None else _game(modes.game.open)
    situation = mode.situation if mode else _guess(question, history, tale, yes_or_no)
    agrees = yes_or_no and (mode.offers if mode else situation is Situation.YES_NO)
    sure = SURE_IN.get(situation, frozenset())

    def meaning(text: str) -> Kind | None:
        if pack.pauses.thinks(text):
            return Kind.THINKING
        text = pack.pauses.latest(text)
        if len(spoken := folded(text)) > LONGEST:
            return None
        if is_request(spoken, sure):
            return Kind.SURE
        if mode and not pack.pauses.may_go_on(text):
            if mode.right(text):
                return Kind.SURE
            if mode.complete(text):
                return Kind.MOVE
        if agrees and pack.pauses.says_yes(text):
            return Kind.YES
        if situation is Situation.YES_NO and pack.pauses.says_no(text):
            return Kind.NO
        return Kind.MOVE if is_request(spoken, COMMANDS) else None

    return Moment(situation, meaning)


def _guess(question: str, history: History, tale: bool, yes_or_no: bool) -> Situation:
    if question and pack.pauses.asks_riddle(question):
        return Situation.RIDDLE
    if any(map(pack.pauses.pretends, history.asked(PRETEND))):
        return Situation.TOGETHER
    if yes_or_no:
        return Situation.YES_NO
    return Situation.TOGETHER if question and tale else Situation.TALK
