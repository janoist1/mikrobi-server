"""The model's reports inside its text. The package contract states the format."""

from dataclasses import dataclass
from enum import StrEnum

MAX_TAG = 600  # Characters. A longer one is dropped like any other malformed one.
MAX_FIELD = 200


class Kind(StrEnum):
    QUIZ = "kvíz"
    RIDDLE = "találós"
    OVER = "vége"


@dataclass(frozen=True, slots=True, repr=False)
class Tag:
    kind: Kind
    question: str
    solution: str
    right: bool | None
    """Of the question that was open before. None if it did not close."""


def parse(text: str) -> Tag | None:
    fields = [" ".join(field.split()) for field in text.split("|")]
    if fields[0].lower() == Kind.OVER:
        fields += [""] * (4 - len(fields))
    if len(fields) != 4 or any(len(field) > MAX_FIELD for field in fields):
        return None
    name, question, solution, result = fields
    if name.lower() not in tuple(Kind) or "[" in text:
        return None
    kind = Kind(name.lower())
    if kind is not Kind.OVER and not (question and solution):
        return None
    return Tag(kind, question, solution, {"jó": True, "rossz": False}.get(result.lower()))


class Tags:
    """Takes the reports out of one streamed reply, however it is split."""

    def __init__(self) -> None:
        self.latest: Tag | None = None
        self._held = ""  # One bracket that may open or close a report.
        self._tag: str | None = None

    def feed(self, text: str) -> list[str | None]:
        """What to say. None stands for the start of a report: nothing belongs to the last
        sentence any more, so it need not wait for the next word."""
        found: list[str | None] = []
        said = ""
        for char in text:
            pair, self._held = self._held + char, ""
            if self._tag is None:
                if pair == "[[":
                    found += [said, None] if said else [None]
                    said, self._tag = "", ""
                elif char == "[":
                    self._held = char
                else:
                    said += pair
            elif pair == "]]":
                self.latest = parse(self._tag) or self.latest
                self._tag = None
            elif char == "]":
                self._held = char
            elif len(self._tag) <= MAX_TAG:
                self._tag += pair
        return [*found, said] if said else found

    def finish(self) -> str:
        """The rest of a reply that ended with one bracket."""
        rest, self._held = self._held if self._tag is None else "", ""
        return rest
