"""The real handshake, owner, session and adapter, around a synthetic transport."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from mikrobi.adapters.v1.hello.negotiation import Server
from mikrobi.adapters.v1.turn.adapter import Adapter, Observed, Talk
from mikrobi.adapters.v1.turn.shape import Message
from mikrobi.adapters.v1.turn.wire import TurnWire
from mikrobi.dialogue.turn.ports import Audio, Role, Window
from mikrobi.identity.directory import Household
from mikrobi.identity.quotas import Quota
from mikrobi.media.codec.opus import Encoder, Format
from mikrobi.media.input.stream import InputStream
from mikrobi.sessions.core.ports import Fence, Frame
from tests.harness.clock import Clock, settle
from tests.sv_022.rig import CORE, Link
from tests.sv_022.rig import Rig as Home

MS = 1_000
SECOND = 1_000_000
SAMPLES = 480  # 20 ms of playback
FRAME = b"\1\0" * SAMPLES
ALL = (*CORE, "silence", "tools", "expressions", "jobs", "schedule", "resume")
SILENT = bytes.fromhex("48010203")


def opus(rate: int, pcm: bytes) -> bytes:
    encoder = Encoder(Format(rate, 20, 512))
    try:
        return encoder.encode(pcm)
    finally:
        encoder.close()


def packet(stream: int, seq: int, payload: bytes = SILENT, *, sample: int | None = None) -> bytes:
    fields = (stream, seq, seq * 320 if sample is None else sample)
    return bytes((1, 0, 0, 0)) + b"".join(n.to_bytes(4) for n in fields) + payload


class Source:
    """Audio of the turn's own reply. None ends it."""

    def __init__(self) -> None:
        self.chunks: asyncio.Queue[bytes | None] = asyncio.Queue()

    def __aiter__(self) -> "Source":
        return self

    async def __anext__(self) -> bytes:
        chunk = await self.chunks.get()
        if chunk is None:
            raise StopAsyncIteration
        return chunk


class Act:
    """A turn whose decisions the test makes. Each one runs inside the turn's own task."""

    def __init__(self, wire: TurnWire, *, manual: bool | None) -> None:
        self.wire, self.manual = wire, manual
        self.heard: list[Audio] = []
        self.stopped: list[tuple[Audio | None, tuple[Window, ...]]] = []
        self.played: list[int] = []
        self.source = Source()
        self.steps: asyncio.Queue[Callable[[], Awaitable[object]] | str] = asyncio.Queue()
        self.on_hear: Callable[[], object] = lambda: None
        self.on_drained: Callable[[], object] = lambda: None
        self.finished: list[int] = []

    def hear(self, audio: Audio) -> None:
        self.heard.append(audio)
        self.on_hear()

    def stop(self, audio: Audio | None, windows: tuple[Window, ...]) -> None:
        self.stopped.append((audio, windows))

    def drained(self) -> None:
        self.on_drained()

    async def __call__(self, fence: Fence, /) -> str:
        while not isinstance(step := await self.steps.get(), str):
            await step()
        return step

    def do(self, step: Callable[[], object]) -> None:
        async def run() -> None:
            step()

        self.steps.put_nowait(run)

    def play(self, role: Role = Role.ANSWER) -> None:
        self.source = Source()

        async def run() -> None:
            self.finished.append(await self.wire.play(role, self.source, self.played.append))

        self.steps.put_nowait(run)

    def say(self, *chunks: bytes, end: bool = True) -> None:
        for chunk in (*chunks, *([None] if end else [])):
            self.source.chunks.put_nowait(chunk)

    def end(self, frame: str) -> None:
        self.steps.put_nowait(frame)


class Stage:
    """SV-017's Dialogue, replaced by acts."""

    def __init__(self) -> None:
        self.acts: list[Act] = []
        self.conversation = 0

    def listen(self, wire: TurnWire, *, manual: bool, called: int = 0) -> Act:
        self.acts.append(Act(wire, manual=manual))
        return self.acts[-1]

    def greet(self, wire: TurnWire) -> Act:
        self.acts.append(Act(wire, manual=None))
        return self.acts[-1]


class Room:
    """One open connection, seen from the device's end of the cable."""

    def __init__(self, link: Link, adapter: Adapter, stage: Stage, clock: Clock) -> None:
        self.link, self.adapter, self.stage, self.clock = link, adapter, stage, clock
        self.session, self.peer = link.session, link.transport
        self.service: list[tuple[Message, str]] = []
        self.seen = len(self.peer.sent)
        self.sid = link.sid

    @property
    def act(self) -> Act:
        return self.stage.acts[-1]

    @property
    def wire(self) -> TurnWire:
        """Of the latest turn, also while it waits for its upload."""
        state = self.adapter._state
        assert state is not None
        return state.wire

    @property
    def streams(self) -> Any:
        return self.adapter._streams

    def text(self, kind: str, /, **fields: object) -> str:
        return json.dumps({"type": kind, "v": 1, "sid": self.sid, **fields}, ensure_ascii=False)

    async def tell(self, kind: str, /, **fields: object) -> None:
        await self.adapter.receive(self.text(kind, **fields))
        await settle()

    async def send(self, raw: bytes) -> None:
        await self.adapter.receive(raw)
        await settle()

    async def listen(self, turn: int = 1, stream: int = 1, mode: str = "auto", pre: int = 0) -> Act:
        fields = {"origin": "button", "mode": mode, "pre_samples": pre}
        await self.tell("listen_open", turn=turn, stream=stream, **fields)
        return self.act

    async def wake(self, turn: int = 1, *, greeting: bool = True) -> None:
        await self.tell("wake_event", turn=turn, source="button", greeting=greeting)

    async def playout(
        self, accepted: int, played: int, *, turn: int = 1, stream: int = 2, drained: bool = False
    ) -> None:
        counts = {"accepted": accepted, "played": played, "underruns": 0}
        queued = 0 if drained else (accepted * SAMPLES - played) // 24
        await self.tell(
            "playout", turn=turn, stream=stream, queued_ms=queued, drained=drained, **counts
        )

    async def speak(self, frames: int = 1, *, end: bool = True, role: Role = Role.ANSWER) -> Act:
        """Reply in the current turn with this many whole frames."""
        self.act.do(lambda: self.act.wire.reply_begin(role))
        self.act.play(role)
        self.act.say(*[FRAME] * frames, end=end)
        await settle()
        return self.act

    def fresh(self) -> list[Any]:
        """The frames since the last look, controls without their envelope."""
        frames, self.seen = self.peer.sent[self.seen :], len(self.peer.sent)
        found: list[Any] = []
        for frame in frames:
            if isinstance(frame, bytes):
                found.append(frame)
                continue
            message = json.loads(frame)
            assert message.pop("v") == 1 and message.pop("sid") == self.sid
            found.append(message)
        return found

    def kinds(self) -> list[str]:
        return ["media" if isinstance(m, bytes) else m["type"] for m in self.fresh()]

    @property
    def closed(self) -> tuple[str, int] | None:
        """The error code and close number of an ended socket."""
        if not self.peer.closed:
            return None
        code = json.loads(self.link.errors[0])["code"] if self.link.errors else ""
        return code, self.peer.closed[0]


def hello(up: int, caps: tuple[str, ...]) -> Any:
    message = dict(type="hello", v=1, board="sim", minor=0, build="b", caps=caps, max_payload=512)
    return json.dumps(message | {"up": [up], "down": [20]})


@asynccontextmanager
async def connected(
    *,
    up: int = 20,
    caps: tuple[str, ...] = ALL,
    talk: Callable[[Link, Clock, asyncio.TaskGroup], Talk] | None = None,
    transport: Any = None,
    clock: Any = None,
    home: Home | None = None,
    new_input: Callable[[int, int], InputStream] = InputStream,
    offer: Frame | None = None,
) -> AsyncIterator[Room]:
    """An adapter behind the committed acknowledgement. The caller reads for it."""
    before = asyncio.all_tasks()
    home = home or Home()
    if clock is not None:
        home.clock = clock
        home.restart()
    home.directory.put_household(Household("home-a", frozenset(ALL), Quota(1000)))
    server = Server(frozenset(caps), durations=frozenset({20, 40, 60}))
    stage = Stage()
    async with asyncio.TaskGroup() as timers:
        async with home.link(server=server, transport=transport) as link:
            observed = Observed(link.guard)
            assert link.peer.receive(offer or hello(up, caps)) is not None
            assert await link.peer.send_ack(observed)
            sent = link.transport.sent[-1]
            assert isinstance(sent, str)
            link.ack, link.session = json.loads(sent), link.peer.session
            link.owner.bind(link.session)
            selection = link.peer.opened
            assert selection is not None
            async with link.session.open():
                service: list[tuple[Message, str]] = []
                adapter = Adapter(
                    observed,
                    link.session,
                    home.clock,
                    selection,
                    timers,
                    link.owner,
                    talk(link, home.clock, timers) if talk else stage,
                    lambda message, raw: service.append((message, raw)),
                    link.finish,
                    new_input,
                )
                room = Room(link, adapter, stage, home.clock)
                room.service = service
                yield room
        for _ in range(3):  # Cancelled timers unwind. settle() belongs to the clock's driver.
            await asyncio.sleep(0)
        assert not timers._tasks, "a timer outlived its turn"
    assert clock is not None or asyncio.all_tasks() == before
