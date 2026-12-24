"""What the talk knows when an upload begins: how long to wait for more words (SV-083).

Known for sure: a running quiz or riddle and its solution, because the model reports both.
Guessed from the words of our latest reply: a riddle without a report, a sum, a question for yes
or no, a tale that ends with a question. Guessed from what the family said: a game of pretend, for
the next PRETEND exchanges. Nobody reports its end. Where nothing fits it is ordinary talk.
"""

from mikrobi.dialogue.game.tags import Kind as Game
from mikrobi.dialogue.turn.history import History
from mikrobi.dialogue.turn.plan import Modes
from mikrobi.language import pack
from mikrobi.language.request import is_request
from mikrobi.language.text import Words, folded
from mikrobi.media.endpoint.kind import Kind
from mikrobi.media.endpoint.policy import Moment, Situation

PRETEND = 6
LONGEST = 12
"""Words of an answer or an order. With more of them only the end is judged."""
SURE = pack.pauses.GIVE_UP | pack.pauses.HELP | pack.requests.STOPS
SURE_IN_A_GAME = SURE | pack.game.STOPS | pack.pauses.IN_A_GAME
COMMANDS = pack.pauses.COMMANDS | pack.requests.SAY_AGAIN


def moment(modes: Modes, history: History) -> Moment:
    solution: Words = ()
    if (tag := modes.game.open) is not None:
        solution = pack.pauses.answer(tag.solution)
        counts = any(word.isdecimal() for word in solution)
        quiz = tag.kind is Game.QUIZ and not counts
        situation = Situation.QUIZ if quiz else Situation.RIDDLE
    else:
        situation = _guess(modes, history)
    game = situation in (Situation.QUIZ, Situation.RIDDLE)

    def meaning(text: str) -> Kind | None:
        if pack.pauses.thinks(text):
            return Kind.THINKING
        if len(spoken := folded(text)) > LONGEST:
            return None
        if is_request(spoken, SURE_IN_A_GAME if game else SURE):
            return Kind.SURE
        if situation is Situation.YES_NO:
            if pack.pauses.says_no(text):
                return Kind.NO
            return Kind.YES if pack.pauses.says_yes(text) else None
        if game and not pack.pauses.may_go_on(text):
            if solution and pack.pauses.answer(text) == solution:
                return Kind.SURE
            if pack.pauses.is_move(text):
                return Kind.MOVE
        return Kind.MOVE if is_request(spoken, COMMANDS) else None

    return Moment(situation, meaning)


def _guess(modes: Modes, history: History) -> Situation:
    question, tale = modes.latest.question()
    if question and pack.pauses.asks_riddle(question):
        return Situation.RIDDLE
    if any(map(pack.pauses.pretends, history.asked(PRETEND))):
        return Situation.TOGETHER
    if question and pack.pauses.asks_yes_or_no(question):
        return Situation.YES_NO
    return Situation.TOGETHER if question and tale else Situation.TALK
