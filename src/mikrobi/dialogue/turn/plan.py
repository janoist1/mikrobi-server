"""How one question is answered: what the model is told beside it, how long and in what tempo."""

from dataclasses import dataclass

from mikrobi.dialogue.game.state import Asked, Game, about
from mikrobi.dialogue.game.tags import Kind, Tag
from mikrobi.dialogue.story.tale import Exchanges, asks_tale, chain, excerpt, told
from mikrobi.dialogue.story.tempo import Tempo, only_tempo
from mikrobi.dialogue.turn.again import Latest
from mikrobi.dialogue.turn.intent import Intent, classify
from mikrobi.language import pack
from mikrobi.providers.tts.text import Style


@dataclass(frozen=True, slots=True, repr=False)
class Plan:
    style: Style
    tale: bool = False
    note: str = ""
    """The server's words to the model, with what was played before if it goes on."""
    say: tuple[str, ...] = ()
    """One of these is the whole answer, and no model is asked."""
    game: bool = False
    """The note asks for a report."""


def _talked(exchanges: Exchanges) -> list[int]:
    """Our own answers to a call, a farewell or a stop say nothing about what was talked about.

    Neither does a reply about a device, of which nothing is left. A gap has no question.
    """
    return [
        at
        for at, (question, answer) in enumerate(exchanges)
        if (answer or not question) and classify(question, first=False) is Intent.QUESTION
    ]


def last_tale(exchanges: Exchanges) -> list[int]:
    """The exchanges that a memory has to keep, so that the tale can go on."""
    talked = _talked(exchanges)
    found = [talked[at] for at in chain([exchanges[at] for at in talked])]
    # With what came between its parts, or that would look like a gap in it.
    between = set(range(found[0], found[-1])) - set(talked) if found else set()
    return sorted({*found, *between})


class Modes:
    """What a conversation has agreed on. It may outlive a connection, but no conversation."""

    def __init__(self, asked: Asked | None = None) -> None:
        """`asked` belongs to the household of the robot. Without it riddles may repeat."""
        self.tempo = Tempo()
        self.game = Game(asked)
        self.latest = Latest()

    def end(self) -> None:
        self.tempo.end()
        self.game.end()
        self.latest.clear()

    def again(self) -> tuple[str, bool]:
        """What to say again, and whether it is of a tale."""
        return self.latest.heard(playing=self.game.running)

    def stops(self, question: str) -> bool:
        """It ends a game. Without one the same words may be a farewell or a stop."""
        return self.game.stopped_by(question)

    def takes(self, question: str) -> bool:
        """A farewell or a stop that belongs to the running game."""
        return self.stops(question) or self.game.may_solve(question)

    def silent(self, plan: Plan, report: Tag | None) -> tuple[str, ...]:
        """What to say for a reply that was nothing but its report. Empty if it was not even that."""
        if not plan.game or report is None:
            return ()
        if report.kind is not Kind.OVER:
            return (report.question,)
        return self.game.close(report)

    def played(self, plan: Plan, report: Tag | None) -> None:
        """The answer was played to its end."""
        if plan.game:
            asks = self.game.commit(report)
            if report is not None:
                self.latest.in_game(asks=asks)

    def aside(self) -> Plan:
        """For a yes or no to a tool. A game keeps its open question."""
        return Plan(self.tempo.style(tale=False))

    def plan(self, question: str, exchanges: Exchanges) -> Plan:
        """Pre: `question` is no call, and a farewell or a stop only if the game takes() it."""
        if self.stops(question):
            return Plan(self.tempo.style(tale=False), say=self.game.result())
        changed = self.tempo.adjust(question, playing=self.game.running)
        if (tale := self.go_on(question, exchanges)) is not None:
            return tale
        talked = [exchanges[at] for at in _talked(exchanges)]
        if asks_tale(question):
            return self._tale(pack.tale.NOTE)
        say = changed if only_tempo(question) else ()
        answer = talked[-1][1] if talked else ""
        playing = not say and (self.game.running or about(question, answer))
        note = self.game.note() if playing else ""
        return Plan(self.tempo.style(tale=False), note=note, say=say, game=playing)

    def beside(self, question: str, exchanges: Exchanges) -> Plan:
        """As plan(), for what a command has left of its sentence. No model is asked but for a
        tale, and an open riddle stays open without one."""
        changed = self.tempo.adjust(question, playing=self.game.running)
        if (tale := self.go_on(question, exchanges)) is not None:
            return tale
        if asks_tale(question):
            return self._tale(pack.tale.NOTE)
        return Plan(self.tempo.style(tale=False), say=changed)

    def go_on(self, question: str, exchanges: Exchanges) -> Plan | None:
        """The next part of a tale, or None if `question` goes on with none. Then nothing changes."""
        tale = told(question, [exchanges[at] for at in _talked(exchanges)])
        return self._tale(pack.tale.next_note(excerpt(tale))) if tale else None

    def refused(self, plan: Plan) -> None:
        """Nobody may be asked for this answer, so all stays as it was, but for the tempo."""
        if plan.game:
            self.game.skip()

    def _tale(self, note: str) -> Plan:
        return Plan(self.tempo.style(tale=True), tale=True, note=note)
