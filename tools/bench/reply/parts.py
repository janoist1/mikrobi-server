"""All glue to modules that have not landed yet, and the doubles that stand in for them.

SV-015: Segments[S] is its text.Segmenter, Speaker[S] its Synthesizer, both with
S = text.Segment. Its thresholds are module constants today, so first_min and
first_force act on SplitText only. SV-016: first_packet stands in for the part of
OutputStream up to the first packet. SV-012: speech.py injects its results.
"""

from asyncio import Event
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from json import dumps
from types import SimpleNamespace
from typing import Any, Protocol

from mikrobi.sessions.core.ports import Clock, Effect, Fence, Frame
from mikrobi.sessions.core.session import Session
from tools.bench.reply.config import Answer

FRAME_BYTES = 960  # 20 ms of 24 kHz mono S16LE.
PACKET = bytes(16 + 60)  # Header and payload sizes only. No codec runs here.


class Spoken(Protocol):
    @property
    def text(self) -> str: ...


class Pcm(Protocol):
    @property
    def pcm(self) -> bytes: ...


class Segments[S](Protocol):
    def feed(self, text: str) -> Sequence[S]: ...

    def finish(self) -> Sequence[S]: ...


class Speaker[S](Protocol):
    """Marks server_synthesis_requested on entry and server_first_synthesis_pcm at the first PCM."""

    def speak(
        self, session: Session, fence: Fence, segment: S
    ) -> AbstractAsyncContextManager[AsyncIterator[Pcm]]: ...


@dataclass(frozen=True, slots=True)
class Segment:
    text: str


@dataclass(frozen=True, slots=True)
class Audio:
    pcm: bytes


class SplitText:
    """End the first segment at a sentence, at a comma after first_min characters or at a word
    from first_force on. Later segments end at sentences. Decide when the next word starts."""

    def __init__(self, first_min: int, first_force: int) -> None:
        self._min, self._force = first_min, first_force
        self._text = ""
        self._first = True

    def feed(self, text: str) -> list[Segment]:
        found: list[Segment] = []
        for char in text:
            if self._text[-1:].isspace() and not char.isspace() and self._ends():
                found.append(self._cut())
            self._text += char
        return found

    def finish(self) -> list[Segment]:
        return [self._cut()] if self._text.strip() else []

    def _ends(self) -> bool:
        head = self._text.rstrip()
        return head.endswith((".", "!", "?")) or (
            self._first
            and (len(head) >= self._force or (len(head) >= self._min and head[-1] in ",;:"))
        )

    def _cut(self) -> Segment:
        text, self._text, self._first = self._text.strip(), "", False
        return Segment(text)


class DelayedSpeaker:
    """Silence after an injected delay. Without pooling every request also pays for a connection."""

    def __init__(self, clock: Clock, delays: Mapping[str, int], pooled: bool) -> None:
        self._clock = clock
        self._wait = delays["synthesis"] + (0 if pooled else delays["connect"])

    @asynccontextmanager
    async def speak(
        self, session: Session, fence: Fence, segment: Segment
    ) -> AsyncIterator[AsyncIterator[Audio]]:
        async def audio() -> AsyncIterator[Audio]:
            await self._clock.delay(self._wait)
            session.mark(fence, "server_first_synthesis_pcm")
            yield Audio(bytes(FRAME_BYTES))

        session.mark(fence, "server_synthesis_requested")
        yield audio()


async def first_packet(
    session: Session, turn: Fence, parts: AsyncIterator[Pcm], clock: Clock, opus_us: int
) -> None:
    """Send one 20 ms packet. What follows it adds nothing to the reply latency."""
    size = 0
    async for part in parts:
        size += len(part.pcm)
        if size >= FRAME_BYTES:
            break
    if not size:
        raise ValueError("no audio")
    stream = session.stream(turn, 2)
    await clock.delay(opus_us)
    session.mark(stream, "server_first_opus")
    if not session.send(stream, PACKET):
        raise ConnectionError


class Wire:
    """The session's Socket. Media waits for the injected send delay before the commit."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._lost = Event()
        self.send_us = 0
        self.ended = Event()  # The current turn wrote its terminal control or lost the socket.

    async def receive(self) -> Frame:
        await self._lost.wait()
        raise EOFError

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        if isinstance(frame, bytes):
            await self._clock.delay(self.send_us)
        if not allowed():
            raise ConnectionError
        committed()
        if isinstance(frame, str):
            self.ended.set()

    def abort(self, code: int) -> None:
        self._lost.set()
        self.ended.set()


def _event(**fields: object) -> bytes:
    return f"data: {dumps(fields, ensure_ascii=False)}\n\n".encode()


def _delta(finish: str | None = None, **fields: object) -> bytes:
    return _event(choices=[{"index": 0, "delta": fields, "finish_reason": finish}])


def _reply(answer: Answer, delays: Mapping[str, int], prompt: int) -> deque[tuple[int, bytes]]:
    """Server-sent events with the wait before each. Usage is estimated at four bytes a token."""
    if answer.call is not None:
        arguments = dumps(answer.call.arguments, ensure_ascii=False)
        function = {"name": answer.call.name, "arguments": arguments}
        call = {"index": 0, "type": "function", "id": "call-0", "function": function}
        said, chunks, finish = arguments, [_delta(tool_calls=[call])], "tool_calls"
    else:
        said, finish = answer.reply, "stop"
        chunks = [_delta(content=word + " ") for word in said.split()]
    waits = [delays["chunk" if i else "first_text"] for i in range(len(chunks))]
    output = (len(said.encode()) + 3) // 4
    usage = {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output}
    end = _delta(finish) + _event(choices=[], usage=usage) + b"data: [DO"
    return deque([*zip(waits, chunks, strict=True), (0, end), (delays["done"], b"NE]\n\n")])


class ScriptedPool:
    """Takes the place of the gateway's HTTP pool. It holds no socket, so nothing can leave."""

    closed = False

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._answer = Answer("")
        self._delays: Mapping[str, int] = {}
        self.bodies: list[dict[str, Any]] = []

    def prepare(self, answer: Answer, delays: Mapping[str, int]) -> None:
        self._answer, self._delays = answer, delays

    async def post(self, url: str, *, json: Any, middlewares: Any, **options: object) -> Any:
        delays = self._delays
        await self._clock.delay(delays["dispatch"])
        self.bodies.append(json)
        middlewares[0].written(1, 1)
        prompt = len(dumps(json, ensure_ascii=False).encode()) // 4
        events = _reply(self._answer, delays, prompt)

        async def read(limit: int) -> bytes:
            wait, data = events.popleft()
            assert len(data) <= limit
            await self._clock.delay(wait)
            return data

        return SimpleNamespace(
            status=200,
            content_type="text/event-stream",
            content=SimpleNamespace(read=read),
            close=lambda: None,
        )
