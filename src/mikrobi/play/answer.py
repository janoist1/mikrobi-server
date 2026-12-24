"""Whether a child's sentence answers a question whose answer is known.

    check("Nem a borz, a vidra!", Answer(right=("a vidra",), wrong=("a borz",)))

RIGHT needs a whole accepted form with nothing around it but small words and words of the
question. WRONG needs one of the known wrong answers in the same way, or another number where
only a number is right. All else that may be an answer is UNSURE, and the model may judge.
The package tells the source.
"""

from dataclasses import dataclass
from enum import StrEnum

from mikrobi.language import pack
from mikrobi.language.hu import play as lang
from mikrobi.language.text import Words, words
from mikrobi.play.speech import Said, settle

SHORT = 3
"""Unknown words that may still be an answer in other words. More of them are a talk."""


class Verdict(StrEnum):
    RIGHT = "right"
    WRONG = "wrong"
    UNSURE = "unsure"


@dataclass(frozen=True, slots=True)
class Named:
    """What was said: an accepted form (0), a wrong one (from 1), or a number of no form."""

    form: int | None = None
    number: int | None = None


def _core(form: str) -> Words:
    said = words(form)
    while len(said) > 1 and lang.fold(said[0]) in lang.ARTICLES:
        said = said[1:]
    return said


@dataclass(frozen=True, slots=True)
class Answer:
    right: tuple[str, ...]
    """Every form that is accepted, also synonyms. Articles do not matter."""
    wrong: tuple[str, ...] = ()
    """The other choices, if some were offered."""
    asked: str = ""
    """The question. Its words are no guess."""

    def __post_init__(self) -> None:
        if not self.right or any(lang.fold(form) in {"", *lang.ARTICLES} for form in self.right):
            raise ValueError("an answer needs a word in each form")


def check(text: str, answer: Answer) -> Verdict | None:
    """None if the words are no answer at all."""
    reader = _Reader(answer)
    said = settle(text, reader.read, lambda one, other: one if one == other else None)
    left = tuple(lang.fold(word) for word in said.left)
    if len(left) > SHORT or not lang.TALK.isdisjoint(left):
        return None
    if said.value is None and not left and not said.doubt:
        return None
    if said.value is None or said.doubt or left or reader.is_asked_about(text):
        return Verdict.UNSURE
    return reader.judge(said)


def begins(text: str, answer: Answer) -> bool:
    """Whether the text is one word that a known answer begins with, as "stop" does a stop sign."""
    said = words(text)
    forms = answer.right + answer.wrong
    return len(said) == 1 and any(" ".join(_core(form)).startswith(said) for form in forms)


class _Reader:
    def __init__(self, answer: Answer) -> None:
        forms = [(0, _core(form)) for form in answer.right]
        forms += [(at, _core(form)) for at, form in enumerate(answer.wrong, 1)]
        # "red bucket" before "bucket", which would leave "red" unexplained.
        self._forms = sorted(forms, key=lambda form: -len(form[1]))
        self._asked = frozenset(lang.fold(word) for word in words(answer.asked))
        self._numbers, self._units = _numbers([_core(form) for form in answer.right])
        self._unit_said = False

    def read(self, said: Words) -> tuple[list[Named], Words]:
        found: list[Named] = []
        left: Words = ()
        at = 0
        while at < len(said):
            form, size = self._form(said[at:])
            word = said[at]
            at += size or 1
            if size:
                found.append(Named(form=form))
            elif self._numbers and self._counts(word, said[at : at + 1]):
                found.append(Named(number=lang.number(word)))
            elif lang.fold(word) in self._units:
                self._unit_said = True
            elif lang.fold(word) not in lang.ANSWER_FILLERS | self._asked:
                left += (word,)
        return found, left

    def is_asked_about(self, text: str) -> bool:
        """Whether a sentence that begins with a question word names an answer: "What is a B?"."""
        asking = {lang.fold(word) for word in pack.endpoint.QUESTION_WORDS}
        for part in text.split("?")[:-1]:
            said = words(part.replace("!", ".").rsplit(".", 1)[-1])
            first = next((w for w in map(lang.fold, said) if w not in lang.ANSWER_FILLERS), "")
            if first in asking and self.read(said)[0]:
                return True
        return False

    def _form(self, said: Words) -> tuple[int, int]:
        for at, form in self._forms:
            if len(said) >= len(form) and all(map(_same, said, form)):
                return at, len(form)
        return 0, 0

    def _counts(self, word: str, after: Words) -> bool:
        """The number one is a number only if no noun but the unit follows. Else it is an article."""
        if lang.fold(word) == lang.ONE:
            return not after or lang.fold(after[0]) in self._units
        return lang.number(word) is not None

    def judge(self, said: Said[Named]) -> Verdict:
        named = said.value or Named()
        if named.number is None:
            return Verdict.WRONG if named.form else Verdict.RIGHT
        if not (self._unit_said or self._units <= self._asked):
            return Verdict.UNSURE
        return Verdict.RIGHT if named.number in self._numbers else Verdict.WRONG


def _same(said: str, word: str) -> bool:
    value = lang.number(word)
    return lang.is_form(said, word) if value is None else lang.number(said) == value


def _numbers(forms: list[Words]) -> tuple[frozenset[int], frozenset[str]]:
    """The accepted numbers and the words beside them, if every form has exactly one number."""
    values = [[n for word in form if (n := lang.number(word)) is not None] for form in forms]
    if any(len(value) != 1 for value in values):
        return frozenset(), frozenset()
    units = (lang.fold(word) for form in forms for word in form if lang.number(word) is None)
    return frozenset(value[0] for value in values), frozenset(units)
