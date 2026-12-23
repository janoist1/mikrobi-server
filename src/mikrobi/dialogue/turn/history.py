"""What was really said. A reply counts up to the last sentence that the device has played."""

from collections import deque
from collections.abc import Callable
from json import dumps

from mikrobi.sessions.core.ports import Clock

INTERRUPTED = "[félbeszakítva]"
MAX_EXCHANGES = 12
EARLIER = "Korábbi beszélgetések:"
PRESENT = "Mostani beszélgetés:"

type Recall = Callable[[], tuple[tuple[str, str], ...]]
"""Question and answer of what was said lately, oldest first. It must not wait."""


def json_bytes(text: str) -> int:
    """The size in the gateway's request, where quotes and line breaks are escaped."""
    return len(dumps(text, ensure_ascii=False).encode())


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
        self._closed = False
        self._played = 0

    def say(self, end: int, text: str, sentence_end: bool) -> None:
        self._segments.append((end, text, sentence_end))

    def close(self) -> None:
        self._closed = True

    def progress(self, played: int) -> None:
        self._played = max(self._played, played)

    @property
    def interrupted(self) -> bool:
        return not self._closed or any(end > self._played for end, _, _ in self._segments)

    @property
    def text(self) -> str:
        heard = [segment for segment in self._segments if segment[0] <= self._played]
        while heard and self.interrupted and not heard[-1][2]:
            heard.pop()
        return " ".join(text for _, text, _ in heard)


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

    `earlier` is what `recall` told at its beginning. It gets only the room and the number of
    exchanges that the conversation itself does not need.
    """

    def __init__(self, recall: Recall = tuple) -> None:
        self._recall = recall
        self.earlier = recall()
        self._replies: list[Spoken] = []
        self.started = False
        """Something was asked, even if the answer was cut off before its first sentence."""

    def open(self, question: str) -> Spoken:
        self.started = True
        spoken = Spoken(question)
        heard = [reply for reply in self._replies if reply.text]
        # The new one counts only once it is heard, so it pushes nothing out yet.
        self._replies = [*heard[-MAX_EXCHANGES:], spoken]
        return spoken

    def clear(self) -> None:
        self.started = False
        self._replies = []
        self.earlier = self._recall()

    def context(self, room: int) -> str:
        """The latest exchanges, oldest first, in at most `room` bytes of JSON."""
        lines: deque[str] = deque()
        for reply in reversed(self._replies):
            if len(lines) == MAX_EXCHANGES:
                break
            if not (text := reply.text):
                continue
            mark = f" {INTERRUPTED}" if reply.interrupted else ""
            line = f"Kérdés: {reply.question}\nVálasz: {text}{mark}"
            # The two quotes stand for the escaped line break between exchanges.
            room -= json_bytes(line)
            if room < 0:
                return "\n".join(lines)
            lines.appendleft(line)
        titles = (EARLIER, PRESENT) if lines else (EARLIER,)
        room -= sum(json_bytes(title) for title in titles)
        earlier = self._earlier_lines(MAX_EXCHANGES - len(lines), room)
        if not earlier:
            return "\n".join(lines)
        return "\n".join([EARLIER, *earlier, *titles[1:], *lines])

    def _earlier_lines(self, count: int, room: int) -> deque[str]:
        lines: deque[str] = deque()
        for question, answer in reversed(self.earlier):
            line = f"Kérdés: {question}\nVálasz: {answer}"
            room -= json_bytes(line)
            if len(lines) == count or room < 0:
                break
            lines.appendleft(line)
        return lines
