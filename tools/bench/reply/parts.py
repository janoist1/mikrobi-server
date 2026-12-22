"""The doubles behind the model and the voice.

speak stands in for SV-015's Synthesizer and for SV-016's OutputStream up to the
first packet. The real ones need a provider, a codec and playout reports, and
their time would still be injected. speech.py does the same for SV-012.
"""

from asyncio import Event
from collections import deque
from collections.abc import Callable, Mapping
from json import dumps
from types import SimpleNamespace
from typing import Any

from mikrobi.sessions.core.ports import Clock, Effect, Fence, Frame
from mikrobi.sessions.core.session import Session
from tools.bench.reply.config import Answer

PACKET = bytes(16 + 60)  # Header and payload sizes only. No codec runs here.


async def speak(
    session: Session, turn: Fence, clock: Clock, delays: Mapping[str, int], pooled: bool
) -> None:
    """One 20 ms packet of silence. What follows it adds nothing to the reply latency.

    Without pooling every synthesis request also pays for a connection.
    """
    session.mark(turn, "server_synthesis_requested")
    await clock.delay(delays["synthesis"] + (0 if pooled else delays["connect"]))
    session.mark(turn, "server_first_synthesis_pcm")
    stream = session.stream(turn, 2)
    await clock.delay(delays["opus"])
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
        chunks = [_delta(content=" " * (i > 0) + word) for i, word in enumerate(said.split())]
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
