"""How one question is answered: what the model is told beside it, how long and in what tempo."""

from dataclasses import dataclass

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


class Modes:
    """What a conversation has agreed on. It may outlive a connection, but no conversation."""

    def __init__(self) -> None:
        self.tempo = Tempo()

    def end(self) -> None:
        self.tempo.end()

    def plan(self, question: str, exchanges: Exchanges) -> Plan:
        """Pre: `question` is neither a call nor a farewell."""
        changed = self.tempo.adjust(question)
        # Our own answers to those say nothing about what was talked about.
        talked = [e for e in exchanges if classify(e[0], first=False) is Intent.QUESTION]
        if tale := told(question, talked):
            return self._tale(GO_ON.format(told=excerpt(tale)))
        if asks_tale(question):
            return self._tale(TALE)
        say = changed if only_tempo(question) else ()
        return Plan(self.tempo.style(tale=False), say=say)

    def _tale(self, note: str) -> Plan:
        return Plan(self.tempo.style(tale=True), tale=True, note=note)
