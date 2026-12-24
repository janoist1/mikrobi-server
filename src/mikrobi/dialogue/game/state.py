"""One game of one robot. The package contract states the rules."""

from collections.abc import Sequence
from typing import Protocol

from mikrobi.dialogue.game.tags import Kind, Tag
from mikrobi.dialogue.phrases import folded, is_request, phrases

ASKED_BYTES = 1_200  # Of the solutions in a note, the newest ones.
SILENT = 2  # Replies in a row without a report, and the game is over.

# Whole words of the model's subject, with any ending: "kvízt", "találósat", "rejtvényes".
_GAMES = ("kviz", "talalos", "rejtveny", "fejtoro")
_YES = phrases(
    "igen", "jó", "jöhet", "persze", "naná", "oké", "rendben", "kezdhetjük", "kezdjük", "kérem",
    "kérek", "játsszunk", "akarok", "szeretnék", "mehet", "igen szeretnék",
)  # fmt: skip
_STOPS = phrases(
    "elég", "elég volt", "elég lesz", "elég a játékból", "elég a kvízből", "ennyi", "ennyi volt",
    "ennyi elég", "befejeztük", "fejezzük be", "hagyjuk abba", "hagyd abba", "abbahagyom",
    "abbahagyjuk", "vége", "vége a játéknak", "nem játszom tovább", "nem játszunk tovább",
    "nem akarok tovább játszani", "nem akarok többet játszani", "ne játsszunk tovább",
    "nem kérek többet", "nem kérek több kérdést", "stop", "állj",
)  # fmt: skip
# "What breaks when you name it?" has this answer, so in a game the model decides what is meant.
_ANSWERS = phrases("csend")

_FORMAT = (
    "A válaszod legvégére ilyenkor írj egy jelentést, amelyet a program kivesz, így senki sem "
    "hallja: [[játék|kérdés|megfejtés|eredmény]]. A játék: kvíz vagy találós. A kérdés az, "
    "amelyre most választ vársz, egy rövid mondatban, a megfejtés pedig egy-két szó. Az eredmény: "
    "jó vagy rossz, ha az eddig nyitott kérdés most lezárult, különben nyitott. Ha a játéknak "
    "vége, vagy más témára tértek át: [[vége|||eredmény]]. A jelentésről ne beszélj."
)
_LEAD = (
    "Egyszerre egy kérdést tegyél fel, a megfejtés nélkül, és várd meg a választ. A rokon "
    "értelmű választ is fogadd el. Rossz válasznál adj egy kis segítséget, a másodiknál áruld "
    "el a megfejtést. Utána jöhet a következő kérdés."
)
_MAYBE = (
    f"Ha most kvízt vagy találós kérdést kérnek tőled, te vezeted a játékot. {_LEAD} {_FORMAT} "
    "Ha nem játékot kérnek, vagy ők adnak fel neked fejtörőt, válaszolj a szokásos módon, "
    "jelentés nélkül."
)


class Asked(Protocol):
    """What the household was asked. SV-071 `memory.asked` keeps it."""

    def latest(self, kind: str) -> Sequence[str]:
        """Solutions, the newest first."""
        ...

    def add(self, kind: str, solution: str) -> None: ...


def about(text: str, answer: str) -> bool:
    """`answer` is our latest one. A yes to an offer in it is about the game as well.

    A wide rule: the note leaves it to the model whether anybody wants to play.
    """
    return _names_game(text) or (_names_game(answer) and is_request(folded(text), _YES))


def _names_game(text: str) -> bool:
    return any(word.startswith(_GAMES) for word in folded(text))


def stops(text: str) -> bool:
    return "?" not in text and is_request(folded(text), _STOPS)


def answers(text: str) -> bool:
    """It would end a conversation, but may solve a riddle."""
    return is_request(folded(text), _ANSWERS)


class Game:
    def __init__(self, asked: Asked | None) -> None:
        self._asked = asked
        self.end()

    def end(self) -> None:
        self._open: Tag | None = None
        self.right = self.total = 0
        self._silent = 0
        self._cut = self._cut_before = False

    @property
    def running(self) -> bool:
        return self._open is not None

    def note(self) -> str:
        """For the reply that starts now. Until commit() it counts as cut off."""
        said = [self._state(), self._used()]
        self._cut_before, self._cut = self._cut, self.running
        return " ".join(part for part in said if part)

    def _state(self) -> str:
        if self._open is None:
            return _MAYBE
        name = "Kvízjáték" if self._open.kind is Kind.QUIZ else "Találós játék"
        cut = (
            "Az előző válaszodat félbeszakították, ezért a háttérből nézd meg, mi hangzott el. "
            if self._cut
            else ""
        )
        return (
            f"{name} folyik, te vezeted. Eddig {self.total} kérdés zárult le, ebből "
            f"{self.right} jó. {cut}A nyitott kérdés: «{self._open.question}» A megfejtése: "
            f"«{self._open.solution}» {_LEAD} {_FORMAT}"
        )

    def _used(self) -> str:
        if self._asked is None:
            return ""
        kinds = [self._open.kind] if self._open else [Kind.RIDDLE, Kind.QUIZ]
        lists = []
        for kind in kinds:
            room, listed = ASKED_BYTES // len(kinds), []
            for solution in self._asked.latest(kind):
                room -= len(solution.encode()) + 2
                if room < 0:
                    break
                listed.append(solution)
            if listed:
                lists.append(f"{kind}: {', '.join(listed)}.")
        if not lists:
            return ""
        return "Ezek a megfejtések már voltak, ilyet ne kérdezz újra. " + " ".join(lists)

    def skip(self) -> None:
        """The reply that note() was for is about something else. All stays as it was."""
        self._cut = self._cut_before

    def commit(self, tag: Tag | None) -> bool:
        """Pre: the reply that note() was for was played to its end. `tag` is its report.

        True if it has asked a new question.
        """
        self._cut = False
        if tag is None:
            self._silent += 1
            if self._silent >= SILENT:
                self.end()
            return False
        self._silent = 0
        before = self._open
        self._count(tag)
        if tag.kind is Kind.OVER:
            self.end()
            return False
        if before is not None and tag.kind is not before.kind:
            self.right = self.total = 0
        new = before is None or folded(tag.solution) != folded(before.solution)
        if new and self._asked is not None:
            self._asked.add(tag.kind, tag.solution)
        self._open = tag
        return new

    def _count(self, tag: Tag) -> None:
        if self._open is not None and tag.right is not None:
            closed = tag.kind is Kind.OVER or folded(tag.solution) != folded(self._open.solution)
            self.total += closed
            self.right += closed and tag.right

    def close(self, tag: Tag) -> tuple[str, ...]:
        """The result, for a last reply that has no words. Empty without a game."""
        if not self.running:
            return ()
        self._count(tag)
        return self.result()

    def result(self) -> tuple[str, ...]:
        """The last words of a game that somebody ended. It is over after this."""
        right, total = self.right, self.total
        self.end()
        if not right:
            return ("Rendben, itt a játék vége. Jó volt veled játszani!",)
        if right == total == 1:
            return ("Rendben, itt a játék vége. Ügyes voltál, eltaláltad!",)
        if right == total:
            return (f"Rendben, itt a játék vége. Mind a {total} válaszod jó volt!",)
        return (f"Rendben, itt a játék vége. {total} kérdésből {right} válaszod volt jó!",)
