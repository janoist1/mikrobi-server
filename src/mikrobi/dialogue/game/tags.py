"""The model's reports inside its text. The package contract states the format."""

from dataclasses import dataclass
from enum import StrEnum

from mikrobi.language import pack
from mikrobi.language.text import folded

MAX_TAG = 600  # Characters. A longer one is dropped like any other malformed one.
MAX_FIELD = 200


class Kind(StrEnum):
    QUIZ = pack.game.QUIZ
    RIDDLE = pack.game.RIDDLE
    OVER = pack.game.OVER


_NAMES = {"".join(folded(kind)): kind for kind in Kind}


@dataclass(frozen=True, slots=True, repr=False)
class Tag:
    kind: Kind
    question: str
    solution: str
    right: bool | None
    """Of the question that was open before. None if it did not close."""


def parse(text: str) -> Tag | None:
    fields = [" ".join(field.split()) for field in text.split("|")]
    kind = _named(fields[0])
    if kind is Kind.OVER:
        fields += [""] * (4 - len(fields))
    if len(fields) != 4 or any(len(field) > MAX_FIELD for field in fields):
        return None
    _, question, solution, result = fields
    if kind is None or "[" in text:
        return None
    if kind is not Kind.OVER and not (question and solution):
        return None
    return Tag(kind, question, solution, pack.game.RESULTS.get(result.lower().strip(" .!")))


def _named(text: str) -> Kind | None:
    """By its first word, however it is written: with more words after it, or without accents."""
    word = "".join(folded(text)[:1])
    return next((kind for name, kind in _NAMES.items() if word.startswith(name)), None)


def _may_name(text: str) -> bool:
    word = "".join(folded(text)[:1])
    return any(name.startswith(word) for name in _NAMES)


class Tags:
    """Takes the reports out of one streamed reply, however it is split.

    A model is careless with brackets. So two of them open a report, and so does one before the
    name of a game. The first closing one ends it. Everything else in brackets is words.
    """

    def __init__(self) -> None:
        self.latest: Tag | None = None
        self._held = ""  # From a bracket on, while it may still open a report.
        self._tag: str | None = None
        self._ended = False

    def feed(self, text: str) -> list[str | None]:
        """What to say. None stands for the start of a report: nothing belongs to the last
        sentence any more, so it need not wait for the next word."""
        found: list[str | None] = []
        said = ""
        for char in text:
            if self._tag is not None:
                if char == "]":
                    self.latest = parse(self._tag) or self.latest
                    self._tag, self._ended = None, True
                elif len(self._tag) <= MAX_TAG:
                    self._tag += char
                continue
            if self._ended and char in "] ":
                continue
            self._ended = False
            if not self._held and char != "[":
                said += char
                continue
            self._held += char
            name = self._held.lstrip("[ ")
            if self._held.replace(" ", "").startswith("[[") or _named(name):
                found += [said, None] if said else [None]
                said, self._held, self._tag = "", "", name
            elif not _may_name(name):
                again = "[" if char == "[" else ""
                said += self._held.removesuffix(again) if again else self._held
                self._held = again
        return [*found, said] if said else found

    def finish(self) -> str:
        """The rest of a reply that ended with an open bracket."""
        rest, self._held = self._held, ""
        return rest
