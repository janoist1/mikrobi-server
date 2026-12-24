"""How one question is answered: what the model is told beside it, how long and in what tempo."""

from dataclasses import dataclass

from mikrobi.dialogue.game.state import Asked, Game, about, stops
from mikrobi.dialogue.game.tags import Kind, Tag
from mikrobi.dialogue.story.tale import GO_ON, TALE, Exchanges, asks_tale, chain, excerpt, told
from mikrobi.dialogue.story.tempo import Tempo, only_tempo
from mikrobi.dialogue.turn.intent import Intent, classify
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
    """Our own answers to a call or a farewell say nothing about what was talked about."""
    return [
        at
        for at, (question, _) in enumerate(exchanges)
        if classify(question, first=False) is Intent.QUESTION
    ]


def last_tale(exchanges: Exchanges) -> list[int]:
    """The exchanges that a memory has to keep, so that the tale can go on."""
    talked = _talked(exchanges)
    return [talked[at] for at in chain([exchanges[at] for at in talked])]


class Modes:
    """What a conversation has agreed on. It may outlive a connection, but no conversation."""

    def __init__(self, asked: Asked | None = None) -> None:
        """`asked` belongs to the household of the robot. Without it riddles may repeat."""
        self.tempo = Tempo()
        self.game = Game(asked)
        self._beside: set[str] = set()
        """Questions about a tool. They come between the parts of a tale and do not end it."""

    def end(self) -> None:
        self.tempo.end()
        self.game.end()
        self._beside.clear()

    def stops(self, question: str) -> bool:
        """It ends a game. Without one the same words may be a farewell."""
        return self.game.running and stops(question)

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
            self.game.commit(report)

    def aside(self, question: str) -> Plan:
        """For a yes or no to a tool. A game keeps its open question."""
        self._beside.add(question)
        return Plan(self.tempo.style(tale=False))

    def tooled(self, question: str, *, tale: bool) -> None:
        """The model used a tool for the latest plan(), so its reply answers no riddle.

        `tale` says that a tale was told as well, which can go on later.
        """
        if not tale:
            self._beside.add(question)
        self.game.skip()

    def plan(self, question: str, exchanges: Exchanges) -> Plan:
        """Pre: `question` is no call, and a farewell only if it stops()."""
        if self.stops(question):
            return Plan(self.tempo.style(tale=False), say=self.game.result())
        changed = self.tempo.adjust(question, playing=self.game.running)
        talked = [
            exchanges[at] for at in _talked(exchanges) if exchanges[at][0] not in self._beside
        ]
        if tale := told(question, talked):
            return self._tale(GO_ON.format(told=excerpt(tale)))
        if asks_tale(question):
            return self._tale(TALE)
        say = changed if only_tempo(question) else ()
        answer = talked[-1][1] if talked else ""
        playing = not say and (self.game.running or about(question, answer))
        note = self.game.note() if playing else ""
        return Plan(self.tempo.style(tale=False), note=note, say=say, game=playing)

    def _tale(self, note: str) -> Plan:
        self.game.end()
        return Plan(self.tempo.style(tale=True), tale=True, note=note)
