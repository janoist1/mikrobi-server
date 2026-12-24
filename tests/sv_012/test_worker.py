"""The session side on the real SV-052 pool. Only the link and the child process are doubles."""

import asyncio
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from threading import Thread

import pytest

from mikrobi.providers.asr import wire, worker
from mikrobi.providers.asr.azure import Pipe, serve
from mikrobi.providers.asr.ports import BYTES_PER_MS, ENDED, Event, Kind, RecognitionError
from mikrobi.providers.asr.turn import MAX_AUDIO_BYTES, Recognition
from mikrobi.providers.asr.worker import AzureConfig, LinkedLease, WorkerRecognizer
from mikrobi.runtime_workers.pool import Admission, Lease, Workers
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import settle
from tests.sv_012.bench import CHUNK, Turn, final, partial, turn, wake_late
from tests.sv_012.fake_sdk import FakeSdk, SpeechRecognizer
from tests.sv_052.test_workers import Stuck

pytestmark = pytest.mark.asyncio
CONFIG = AzureConfig("syntheticKey1", "westeurope")


class MemoryLink:
    """The parent's end. The test plays the child."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.incoming = asyncio.StreamReader()
        self.closed = False
        self.take = True

    async def send(self, data: bytes) -> None:
        if self.closed:
            raise OSError
        self.sent.append(data)
        if self.take and data[:1] == wire.Tag.AUDIO.value:
            self.reply(wire.pack(wire.Tag.TAKEN))

    async def receive(self, size: int) -> bytes:
        try:
            return await self.incoming.readexactly(size)
        except asyncio.IncompleteReadError as error:
            return error.partial

    def reply(self, data: bytes) -> None:
        self.incoming.feed_data(data)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.incoming.feed_eof()


class Linked:
    """The missing part of SV-052: a lease that knows its child's stream."""

    def __init__(self, lease: Lease, link: worker.Link) -> None:
        self.lease, self.link = lease, link
        self.cancel, self.join = lease.cancel, lease.join


class Bench:
    def __init__(self, t: Turn, pool: Workers, children: list[Stuck]) -> None:
        self.t, self.pool, self.children = t, pool, children
        self.port: Admission = pool.bind(t.session)
        self.link = MemoryLink()
        self.deadline = 0

    def try_acquire(
        self, fence: Fence, deadline_us: int, work: Callable[[Pipe], None]
    ) -> LinkedLease | None:
        self.deadline = deadline_us
        lease = self.port.try_acquire(fence, deadline_us, work)  # type: ignore[arg-type]
        return Linked(lease, self.link) if lease else None

    def recognizer(self) -> WorkerRecognizer:
        return WorkerRecognizer(self.t.session, self.t.clock, self.t.fence, self, CONFIG)

    def start(self) -> Recognition:
        return self.t.recognize(self.recognizer())

    def exits(self, status: int = 0) -> None:
        self.children[0].status = status
        self.children[0].exited.set()


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> list[Stuck]:
    warmed: list[Stuck] = []

    async def warm(effect: object) -> Stuck:
        assert effect is serve
        warmed.append(Stuck())
        return warmed[-1]

    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
    return warmed


@asynccontextmanager
async def bench(children: list[Stuck]) -> AsyncIterator[Bench]:
    async with turn() as t:
        async with Workers(t.clock, blocking=serve) as pool:  # type: ignore[arg-type]
            try:
                yield Bench(t, pool, children)
            finally:
                # A failed assertion must not leave the pool waiting for a stuck double.
                for child in children:
                    child.exited.set()
                t.session.close()
                await settle()


async def test_turn_over_one_leased_child(children: list[Stuck]) -> None:
    async with bench(children) as b:
        idle = b.t.clock.pending
        heard = b.start()
        await b.t.play(heard, 1_600)
        assert b.link.sent[0] == wire.pack_begin(CONFIG.key, CONFIG.region, ())
        assert len(b.link.sent) == 81 and children[0].actions == ["start"]
        # The lease outlives every window of the longest turn and the orderly exit.
        longest = MAX_AUDIO_BYTES // BYTES_PER_MS * 1_000 + 800_000 + 1_200_000 + 2_000_000
        assert b.deadline >= longest + worker.EXIT_US
        b.link.reply(wire.pack_event(partial("igen", 900)))
        await settle()
        assert heard.hypothesis and heard.hypothesis.text == "igen"
        b.link.reply(wire.pack_event(final("", 900)))
        task = asyncio.create_task(heard.finish(voiced_us=1_600_000))
        await settle()
        assert b.link.sent[-1] == wire.pack(wire.Tag.END)
        b.link.reply(wire.pack_event(ENDED))
        await settle()
        assert b.link.sent[82] == b.link.sent[0]  # The retry stays in the same child.
        assert b"".join(frame[5:] for frame in b.link.sent[83:-1]) == CHUNK * 80
        b.link.reply(wire.pack_event(final("Igen.", 900)) + wire.pack_event(ENDED))
        result = await task
        assert (result.text, result.retried) == ("Igen.", True)
        assert b.link.closed and b.pool.usage == (0, 1)
        b.exits()
        await settle()
        assert b.pool.usage == (0, 0) and b.t.session.live(b.t.fence)
        assert children[0].actions == ["start", "wait"] and len(children) == 2
        assert b.t.clock.pending == idle


async def test_each_chunk_waits_for_the_child(children: list[Stuck]) -> None:
    async with bench(children) as b:
        b.link.take = False
        heard = b.start()
        await b.t.play(heard, 100)
        assert len(b.link.sent) == 2  # Begin and one chunk. The rest stays in the bridge.
        b.link.reply(wire.pack(wire.Tag.TAKEN))
        await settle()
        assert len(b.link.sent) == 3 and b.t.session.live(b.t.fence)


@pytest.mark.parametrize("late", [1, 20_001])
async def test_acknowledgement_just_inside_the_horizon_counts(
    children: list[Stuck], late: int
) -> None:
    async with bench(children) as b:
        b.link.take = False
        heard = b.start()
        assert heard.feed(CHUNK)
        await b.t.clock.advance(799_999)
        wake_late(b.t.clock, late)
        # The stalled loop reads the waiting bytes in the pass in which the watcher wakes.
        asyncio.get_running_loop().call_soon(b.link.reply, wire.pack(wire.Tag.TAKEN))
        await settle()
        assert b.t.session.live(b.t.fence) and heard.alarmed
        assert not b.t.counters.get("timeouts")
        assert heard.feed(CHUNK)
        await b.t.clock.advance(800_000)
        assert b.t.counters["timeouts"] == 1 and not b.t.session.live(b.t.fence)


async def test_child_that_hangs_at_exit_does_not_fail_the_turn(children: list[Stuck]) -> None:
    async with bench(children) as b:
        heard = b.start()
        await settle()
        b.link.reply(wire.pack_event(final("Igen.", 0)))
        task = asyncio.create_task(heard.finish(voiced_us=0))
        await settle()
        b.link.reply(wire.pack_event(ENDED))
        assert (await task).text == "Igen."
        await b.t.clock.advance(worker.EXIT_US - 1)
        assert children[0].actions == ["start"]
        await b.t.clock.advance(1)
        assert children[0].actions[:2] == ["start", "terminate"]
        await b.t.clock.advance(100_000)
        assert children[0].actions[-2:] == ["kill", "wait"]
        assert b.pool.usage == (0, 0) and b.t.session.live(b.t.fence)


async def test_expired_lease_ends_the_turn(children: list[Stuck]) -> None:
    async with bench(children) as b:
        events: list[Event] = []
        assert b.t.session.spawn(b.t.fence, lambda _: b.recognizer().begin((), events.append))
        await b.t.clock.advance(worker.LEASE_US - 60_001)  # The pool acts 60 ms early.
        assert b.t.session.live(b.t.fence)
        await b.t.clock.advance(1)
        assert not b.t.session.live(b.t.fence) and b.t.counters["timeouts"] == 1
        await b.t.clock.advance(100_000)
        assert children[0].actions[-2:] == ["kill", "wait"]
        b.link.close()  # The real stream ends with its process.
        await settle()
        assert not b.t.session.live(b.t.fence) and b.pool.usage == (0, 0)


@pytest.mark.parametrize("answered", [False, True])
async def test_crashed_child_ends_the_turn_once(children: list[Stuck], answered: bool) -> None:
    """The pool can see the crash before the stream ends, while a final text is held."""
    async with bench(children) as b:
        heard = b.start()
        await settle()
        b.link.reply(wire.pack_event(final("Igen.", 0)))
        task = asyncio.create_task(heard.finish(voiced_us=0))
        await settle()
        if answered:
            b.link.reply(wire.pack_event(ENDED))
            assert (await task).text == "Igen."
        assert b.t.session.live(b.t.fence) and not b.t.peer.sent
        b.exits(status=1)
        await settle()
        assert not b.t.session.live(b.t.fence) and b.pool.usage == (0, 0)
        if not answered:
            with pytest.raises(RecognitionError, match="fenced"):  # The held text is not a result.
                await task
        await b.t.clock.advance(100_000)
        assert b.t.peer.sent == ["cancel"] and b.link.closed
        assert not b.t.counters.get("timeouts") and children[0].actions == ["start", "wait"]


async def test_abort_kills_a_hung_child(children: list[Stuck]) -> None:
    async with bench(children) as b:
        b.link.take = False
        heard = b.start()
        assert heard.feed(CHUNK)
        await settle()
        start = b.t.clock.now
        assert b.t.session.peer_cancel(b.t.fence, "ack") and b.link.closed
        await b.t.clock.advance(100_000)
        assert children[0].actions[-2:] == ["kill", "wait"]
        stopped = b.t.session.trace.markers["server_abort_local_work_stopped"]
        assert stopped is not None and stopped <= start + 100_000
        assert b.pool.usage == (0, 0)


@pytest.mark.parametrize(
    "data",
    [
        None,
        b"V\0",
        b"V\0\0\0\x05[",
        b"?\0\0\0\0",
        wire.pack(wire.Tag.EVENT, b"7"),
        wire.pack(wire.Tag.TAKEN),
        wire.pack(wire.Tag.END),
    ],
)
async def test_lost_or_confused_child_fails_the_turn(
    children: list[Stuck], data: bytes | None
) -> None:
    async with bench(children) as b:
        heard = b.start()
        await settle()
        if data:
            b.link.reply(data)
        if data is None or len(data) < 5 or data.endswith(b"["):
            b.link.incoming.feed_eof()
        await settle()
        assert b.link.closed and not b.t.session.live(b.t.fence)
        with pytest.raises(RecognitionError, match="provider"):
            await heard.finish(voiced_us=0)
        assert b.t.peer.sent == ["cancel"]


async def test_no_slot_is_refused_without_waiting(children: list[Stuck]) -> None:
    async with bench(children) as b:
        first = b.port.try_acquire(b.t.fence, 1_000_000, serve)  # type: ignore[arg-type]
        assert first
        heard = b.start()
        await settle()
        assert not b.link.sent and not b.t.session.live(b.t.fence)
        with pytest.raises(RecognitionError, match="busy"):
            await heard.finish(voiced_us=0)


async def test_calls_after_close(children: list[Stuck]) -> None:
    async with bench(children) as b:
        recognizer = b.recognizer()
        for call in (recognizer.write(CHUNK), recognizer.end()):
            with pytest.raises(RecognitionError, match="provider"):
                await call
        recognizer.close()
        with pytest.raises(RecognitionError, match="fenced"):
            await recognizer.begin((), lambda _: None)
        late = b.recognizer()
        assert b.t.session.spawn(b.t.fence, lambda _: late.begin((), lambda _: None))
        late.close()
        await settle()
        assert not b.link.sent and children[0].actions == []


async def test_turn_that_is_leaving_returns_its_slot(
    children: list[Stuck], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with bench(children) as b:
        spawn, calls = b.t.session.spawn, 0

        def once(*args: object) -> bool:
            nonlocal calls
            calls += 1
            return calls == 1 and spawn(*args)  # type: ignore[arg-type]

        monkeypatch.setattr(b.t.session, "spawn", once)
        with pytest.raises(RecognitionError, match="fenced"):
            await b.recognizer().begin((), lambda _: None)
        await settle()
        assert calls == 2 and b.pool.usage == (0, 0) and not children[0].actions


async def test_dead_fence_gets_no_child(children: list[Stuck]) -> None:
    async with bench(children) as b:
        recognizer = b.recognizer()
        assert b.t.session.peer_cancel(b.t.fence, "ack")
        with pytest.raises(RecognitionError, match="busy"):
            await recognizer.begin((), lambda _: None)


@pytest.mark.parametrize(
    ("key", "region"),
    [("", "westeurope"), ("k", ""), ("k", "evil.test/x"), ("k", "WestEurope"), ("k\n", "we")],
)
async def test_config_is_checked_and_redacted(key: str, region: str) -> None:
    with pytest.raises(ValueError) as caught:
        AzureConfig(key, region)
    assert "evil" not in str(caught.value)
    assert "synthetic" not in repr(CONFIG) and "westeurope" not in repr(CONFIG)


class SocketLink:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer

    async def send(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def receive(self, size: int) -> bytes:
        try:
            return await self.reader.readexactly(size)
        except asyncio.IncompleteReadError as error:
            return error.partial

    def close(self) -> None:
        self.writer.close()


async def test_both_sides_over_a_real_stream() -> None:
    """The real child code on a thread. The end of the audio triggers the fake SDK's answer."""

    def prepare(recognizer: SpeechRecognizer) -> None:
        def answer() -> None:
            recognizer.text("RecognizedSpeech", "Árvíztűrő.", 0, len(recognizer.stream.data) // 32)
            recognizer.session_stopped.fire()

        recognizer.stream.on_close = answer

    sdk = FakeSdk(prepare)
    ours, theirs = socket.socketpair()
    link = SocketLink(*await asyncio.open_connection(sock=ours))

    def main() -> None:
        with theirs:
            serve(theirs, lambda: sdk)

    child = Thread(target=main)
    child.start()
    events: list[Event] = []
    ended = asyncio.Event()

    def emit(event: Event) -> None:
        events.append(event)
        if event.kind is Kind.ENDED:
            ended.set()

    async with turn() as t:

        class Lease:
            def __init__(self) -> None:
                self.link = link

            def cancel(self, deadline_us: int) -> None: ...

            async def join(self) -> None: ...

        class Port:
            def try_acquire(self, fence: Fence, deadline_us: int, work: object) -> Lease:
                return Lease()

        recognizer = WorkerRecognizer(t.session, t.clock, t.fence, Port(), CONFIG)
        async with asyncio.timeout(10):
            await recognizer.begin(("Mikrobi",), emit)
            for _ in range(5):
                await recognizer.write(CHUNK)
            await recognizer.end()
            await ended.wait()
        recognizer.close()
        await link.writer.wait_closed()
    child.join(10)
    assert not child.is_alive() and events == [final("Árvíztűrő.", 100), ENDED]
    assert sdk.made[0].phrases == ["Mikrobi"] and sdk.made[0].config.subscription == CONFIG.key
