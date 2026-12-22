"""One live turn on virtual time, and a recognizer that the test drives by hand."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from mikrobi.identity.principals import Scope
from mikrobi.providers.asr.phrases import PhraseSet
from mikrobi.providers.asr.ports import (
    Emit,
    Event,
    Failure,
    Kind,
    RecognitionError,
    Recognizer,
    Result,
)
from mikrobi.providers.asr.turn import Recognition
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import Peer, make, waiting

SCOPE = Scope("p", "d", "s", 1)  # The one that make() admits.
CHUNK = bytes(640)  # 20 ms


def partial(text: str, ms: int) -> Event:
    return Event(Kind.PARTIAL, text, ms * 1_000)


def final(text: str, ms: int) -> Event:
    return Event(Kind.FINAL, text, ms * 1_000)


def wake_late(clock: Clock, us: int) -> None:
    """Move time without the passes that Clock.advance grants first, like a stalled loop does."""
    clock.now += us
    for at, _, waiter in clock._waiting:
        if at <= clock.now and not waiter.done():
            waiter.set_result(None)


class Manual:
    """Records calls. A cleared gate holds the next call of that name."""

    def __init__(self) -> None:
        self.gates = {name: asyncio.Event() for name in ("begin", "write", "end")}
        for gate in self.gates.values():
            gate.set()
        self.emits: list[Emit] = []
        self.audio: list[bytes] = []
        self.phrases: list[tuple[str, ...]] = []
        self.ends = self.closes = 0
        self.fault: Exception | None = None

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        await self.gates["begin"].wait()
        self.phrases.append(phrases)
        self.emits.append(emit)
        self.audio.append(b"")

    async def write(self, pcm: bytes) -> None:
        await self.gates["write"].wait()
        if self.fault:
            raise self.fault
        self.audio[-1] += pcm

    async def end(self) -> None:
        await self.gates["end"].wait()
        self.ends += 1

    def close(self) -> None:
        self.closes += 1


class Turn:
    def __init__(self, clock: Clock, session: Session, peer: Peer, fence: Fence) -> None:
        self.clock, self.session, self.peer, self.fence = clock, session, peer, fence

    def recognize(self, recognizer: Recognizer, phrases: PhraseSet | None = None) -> Recognition:
        return Recognition(
            self.session, self.clock, self.fence, recognizer, phrases or PhraseSet(SCOPE)
        )

    async def play(self, heard: Recognition, ms: int) -> None:
        """Feed silence bytes in real time. Only their count matters to a double."""
        for _ in range(ms // 20):
            assert heard.feed(CHUNK)
            await self.clock.advance(20_000)

    @property
    def counters(self) -> dict[str, int]:
        return self.session.trace.counters


@asynccontextmanager
async def turn(*, demo: bool = False) -> AsyncIterator[Turn]:
    clock, peer = Clock(), Peer()
    session = make(peer, clock, demo=demo)
    async with session.open():
        fence = session.start(1, waiting, "cancel")
        await settle()
        yield Turn(clock, session, peer, fence)


def finishing(
    heard: Recognition, voiced_us: int = 1_000_000, since: int | None = None
) -> asyncio.Task[Result]:
    return asyncio.create_task(heard.finish(voiced_us=voiced_us, since_reply_us=since))


async def failed(t: Turn, heard: Recognition, failure: Failure) -> None:
    """The recognizer's failure is visible to the peer and ends the turn."""
    assert not t.session.live(t.fence) and heard.hypothesis is None
    await settle()
    assert t.peer.sent == ["cancel"]
    assert t.session.trace.markers["server_asr_cancel_dispatched"] is not None
    assert t.session.trace.markers["server_abort_local_work_stopped"] is not None
    assert t.session.trace.markers["server_asr_final"] is None
    with pytest.raises(RecognitionError, match=f"^{failure.value}$"):
        await heard.finish(voiced_us=0)


def replayed(manual: Manual) -> bool:
    return len(manual.audio) == 2
