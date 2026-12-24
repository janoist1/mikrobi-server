"""What was really said. A reply counts up to the last sentence that the device has played."""

from collections import deque
from collections.abc import Callable

from mikrobi.dialogue.prompt import json_bytes
from mikrobi.language import pack
from mikrobi.sessions.core.ports import Clock

MAX_EXCHANGES = 12
LONG = 1_200  # Characters of one answer in a prompt.

type Recall = Callable[[], tuple[tuple[str, str], ...]]
"""Question and answer of what was said lately, oldest first. It must not wait."""


def _short(answer: str) -> str:
    """A tale would leave no room for anything else that was said."""
    if len(answer) <= LONG:
        return answer
    return f"{answer[: LONG // 4]} […] {answer[-LONG * 3 // 4 :]}"


def _joined(segments: list[tuple[int, str, bool]]) -> str:
    return " ".join(text for _, text, _ in segments)


class Spoken:
    """One question and the reply to it, on the sample clock of the reply stream.

    Pre: say() in stream order with the exclusive end of each segment, close()
    after the last one. progress() may come at any time, also after the fence.
    Inv: the played position only grows. The text is a prefix of the reply that
    ends with a sentence, or the whole reply.
    """

    def __init__(self, question: str) -> None:
        self.question = question
        self._segments: list[tuple[int, str, bool]] = []
        self._own: int | None = None  # So many segments are not about a device.
        self._closed = False
        self._played = 0

    def say(self, end: int, text: str, sentence_end: bool) -> None:
        self._segments.append((end, text, sentence_end))

    def beside(self, *, whole: bool) -> None:
        """As in the port Wire."""
        if self._own is None:
            self._own = 0 if whole else len(self._segments)

    def close(self) -> None:
        self._closed = True

    def progress(self, played: int) -> None:
        self._played = max(self._played, played)

    @property
    def interrupted(self) -> bool:
        return not self._closed or any(end > self._played for end, _, _ in self._segments)

    @property
    def text(self) -> str:
        return _joined(self._heard())

    @property
    def own(self) -> str:
        """The text without what tells of a device."""
        return _joined(self._heard()[: self._own])

    def tail(self, room: int) -> str:
        """The last whole sentences in so many characters, and at least one."""
        sentences: list[str] = []
        begun: list[tuple[int, str, bool]] = []
        for segment in self._heard():
            begun.append(segment)
            if segment[2]:
                sentences.append(_joined(begun))
                begun = []
        if begun:
            sentences.append(_joined(begun))
        size = len(sentences) - 1
        while size > 0 and len(" ".join(sentences[size - 1 :])) <= room:
            size -= 1
        return " ".join(sentences[max(size, 0) :])

    def _heard(self) -> list[tuple[int, str, bool]]:
        heard = [segment for segment in self._segments if segment[0] <= self._played]
        while heard and self.interrupted and not heard[-1][2]:
            heard.pop()
        return heard


class Activity:
    """When somebody last spoke in one conversation. It stays as it was when that one ends."""

    def __init__(self, clock: Clock, at: int | None = None) -> None:
        self._clock = clock
        self.at = at

    @property
    def idle_us(self) -> int | None:
        """None if nobody has spoken yet."""
        return None if self.at is None else self._clock.now - self.at


class History:
    """One conversation. A reply of which no sentence was played leaves no trace.

    `earlier` is what `recall` told at its beginning, or at the first turn after a clear(). It
    gets only the room and the number of exchanges that the conversation itself does not need.
    """

    def __init__(self, recall: Recall = tuple) -> None:
        self._recall = recall
        self.own = recall
        """As `recall`, but of each answer only what does not tell of a device."""
        self.about: Callable[[int], str] = lambda room: ""
        """What stands in front of all that was said, SV-060, in this many bytes of JSON."""
        self.earlier = recall()
        self._stale = False
        self._replies: list[Spoken] = []
        self.started = False
        """Something was asked, even if the answer was cut off before its first sentence."""

    def open(self, question: str) -> Spoken:
        self.started = True
        self._refresh()
        spoken = Spoken(question)
        heard = [reply for reply in self._replies if reply.text]
        # The new one counts only once it is heard, so it pushes nothing out yet.
        self._replies = [*heard[-MAX_EXCHANGES:], spoken]
        return spoken

    def exchanges(self) -> tuple[tuple[str, str], ...]:
        """Question and answer of all that was heard, oldest first, for the next Plan.

        What tells of a device is left out, so an answer may be empty.
        A store has the present ones too, and the one that a lost connection cut off.
        """
        return self.own() or tuple((r.question, r.own) for r in self._replies if r.text)

    def asked(self, last: int) -> tuple[str, ...]:
        """The latest questions of the present conversation that got a reply."""
        return tuple(reply.question for reply in self._replies if reply.text)[-last:]

    def clear(self) -> None:
        """Also what is playing now. The next turn recalls it, if it is still stored then."""
        self.started = False
        self._replies = []
        self.earlier = ()
        self._stale = True

    def _refresh(self) -> None:
        if self._stale:
            self._stale = False
            self.earlier = self._recall()

    def context(self, room: int) -> str:
        """`about` and the latest exchanges, oldest first, in at most `room` bytes of JSON."""
        self._refresh()
        if not (about := self.about(room)):
            return self._said(room)
        return "\n".join(filter(None, (about, self._said(room - json_bytes(about)))))

    def _said(self, room: int) -> str:
        lines: deque[str] = deque()
        for reply in reversed(self._replies):
            if len(lines) == MAX_EXCHANGES:
                break
            if not (text := reply.text):
                continue
            mark = f" {pack.prompt.INTERRUPTED}" if reply.interrupted else ""
            line = pack.prompt.exchange(reply.question, _short(text) + mark)
            # The two quotes stand for the escaped line break between exchanges.
            room -= json_bytes(line)
            if room < 0:
                break
            lines.appendleft(line)
        titles = (pack.prompt.EARLIER, pack.prompt.PRESENT) if lines else (pack.prompt.EARLIER,)
        room -= sum(json_bytes(title) for title in titles)
        earlier = self._earlier_lines(MAX_EXCHANGES - len(lines), room)
        if not earlier:
            return "\n".join(lines)
        return "\n".join([pack.prompt.EARLIER, *earlier, *titles[1:], *lines])

    def _earlier_lines(self, count: int, room: int) -> deque[str]:
        lines: deque[str] = deque()
        for question, answer in reversed(self.earlier):
            if not answer:
                break  # Something is missing here. What is older is kept for a tale only.
            line = pack.prompt.exchange(question, _short(answer))
            room -= json_bytes(line)
            if len(lines) == count or room < 0:
                break
            lines.appendleft(line)
        return lines
