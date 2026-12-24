"""How one question is answered: what the model is told beside it, how long and in what tempo."""

from dataclasses import dataclass

from mikrobi.dialogue.game.state import Asked, Game, about, stops
from mikrobi.dialogue.game.tags import Tag
from mikrobi.dialogue.story.tale import GO_ON, TALE, Exchanges, asks_tale, excerpt, told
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


class Modes:
    """What a conversation has agreed on. It may outlive a connection, but no conversation."""

    def __init__(self, asked: Asked | None = None) -> None:
        """`asked` belongs to the household of the robot. Without it riddles may repeat."""
        self.tempo = Tempo()
        self.game = Game(asked)

    def end(self) -> None:
        self.tempo.end()
        self.game.end()

    def stops(self, question: str) -> bool:
        """It ends a game. Without one the same words may be a farewell."""
        return self.game.running and stops(question)

    def played(self, plan: Plan, report: Tag | None) -> None:
        """The answer was played to its end."""
        if plan.game:
            self.game.commit(report)

    def plan(self, question: str, exchanges: Exchanges) -> Plan:
        """Pre: `question` is no call, and a farewell only if it stops()."""
        if self.stops(question):
            return Plan(self.tempo.style(tale=False), say=self.game.result())
        changed = self.tempo.adjust(question, playing=self.game.running)
        # Our own answers to those say nothing about what was talked about.
        talked = [e for e in exchanges if classify(e[0], first=False) is Intent.QUESTION]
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
