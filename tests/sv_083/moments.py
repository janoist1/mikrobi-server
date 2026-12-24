"""The situations of a talk, made as the dialogue finds them."""

from mikrobi.dialogue.game.tags import parse
from mikrobi.dialogue.turn.history import History, Spoken
from mikrobi.dialogue.turn.moment import moment
from mikrobi.dialogue.turn.plan import Modes
from mikrobi.media.endpoint.policy import Moment, Situation


def heard(text: str, question: str = "") -> Spoken:
    """Played to its end."""
    spoken = Spoken(question)
    spoken.say(480, text, True)
    spoken.close()
    spoken.progress(480)
    return spoken


def after(reply: str = "", *, report: str = "", asked: str = "", tale: bool = False) -> Moment:
    """`reply` was said last, on the request `asked`, with this report of a game."""
    modes, history = Modes(), History()
    if report:
        modes.game.commit(parse(report))
    if asked:
        spoken = history.open(asked)
        spoken.say(1, "Jó.", True)
        spoken.progress(1)
    if reply:
        modes.latest.last = heard(reply)
        modes.latest.open(modes.latest.last, tale=tale)
    return moment(modes, history)


MOMENTS = {
    Situation.TALK: after("A hold ma kerek."),
    Situation.YES_NO: after("Szép az idő. Kapcsoljam fel a lámpát?"),
    Situation.QUIZ: after(report="kvíz|Mi a főváros?|Budapest|nyitott"),
    Situation.RIDDLE: after(report="találós|Fején ül, mi az?|sapka|nyitott"),
    Situation.TOGETHER: after("Jó.", asked="Játsszuk azt, hogy te vagy a boltos!"),
}
