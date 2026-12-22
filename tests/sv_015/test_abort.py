"""Every way out ends the request, returns the slot and lets nothing late through."""

import asyncio

import pytest
from aiohttp import ThreadedResolver
from aiohttp.abc import ResolveResult

from mikrobi.providers.tts.azure import RESPONSE_US, open_azure
from mikrobi.providers.tts.resolver import Resolver
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import Clock, settle
from tests.sv_015.test_azure import SECOND, Rig, rig
from tests.sv_015.wire import CONFIG, HELLO, VOICE, Net, Run, Wire, idle

pytestmark = pytest.mark.asyncio
__all__ = ["rig"]
STAGES = ["connect", "headers", "first", "body", "consumer"]


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("origin", ["peer", "local", "socket"])
async def test_abort_leaves_no_producer(rig: Rig, stage: str, origin: str) -> None:
    run, first, second = rig.run, Wire(), Wire()
    rig.wires(None if stage == "connect" else first, second)
    if stage == "consumer":
        run.gate.clear()  # The turn waits elsewhere, not in the provider.
    fence = run.begin(rig.tts)
    await rig.clock.advance(1000)
    if stage not in ("connect", "headers"):
        first.headers()
        if stage != "first":
            first.body(b"\1\2\3")
        await settle()
    parts = len(run.parts)
    assert parts == (stage in ("body", "consumer"))
    if origin == "peer":
        assert run.session.peer_cancel(fence, "ack")
    elif origin == "local":
        assert run.session.cancel(fence, "cancel")
    else:
        run.session.close()
    # Dispatched in the same step, before any task runs.
    sent = stage != "connect"
    assert first.aborts == sent
    assert run.marks()["dispatched"] == (1001 if sent else None)
    if sent and stage != "headers":
        first.protocol.data_received(b"2\r\n\4\5\r\n0\r\n\r\n")
    await settle()
    assert len(run.parts) == parts and idle(rig.tts)
    assert run.marks()["stopped"] == 1001
    assert not rig.clock.pending or origin == "local"
    if origin == "peer":
        run.gate.set()
        run.begin(rig.tts, turn=2)
        await settle()
        second.reply(b"\6\7")
        await settle()
        assert run.pcm[-2:] == b"\6\7" and run.peer.sent == ["ack", "end"]
        assert second.aborts == 0


@pytest.mark.parametrize("headers", [False, True])
async def test_turn_leaves_before_the_connection_is_gone(rig: Rig, headers: bool) -> None:
    """The slot stays taken until then, and the peer still gets its acknowledgement."""
    wire, other = Wire(held=True), Wire()
    rig.wires(wire, other)
    fence = rig.run.begin(rig.tts)
    await settle()
    if headers:
        wire.headers()
        await settle()
    assert rig.run.session.peer_cancel(fence, "ack")
    await settle()
    assert wire.aborts == 1 and rig.tts.usage == 1
    assert rig.run.marks()["stopped"] == 1 and rig.run.peer.sent == ["ack"]
    await rig.clock.advance(1_000_000)
    assert rig.tts.usage == 1 and not rig.run.peer.closed
    wire.drop(OSError())
    await settle()
    assert rig.tts.usage == 0


async def test_service_exit_waits_for_the_last_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, wire = Clock(), Wire(held=True)
    run = Run(clock)
    Net(monkeypatch, wire)
    leave = asyncio.Event()

    async def service() -> None:
        async with open_azure(CONFIG, VOICE, clock) as tts, run.session.open():
            run.begin(tts)
            await leave.wait()

    task = asyncio.create_task(service())
    await settle()
    leave.set()
    await settle()
    assert wire.aborts == 1 and not task.done()
    wire.drop()
    await settle()
    assert task.done() and task.exception() is None


@pytest.mark.parametrize("cause", ["timeout", "rejected", "incomplete"])
async def test_failure_fences_before_cleanup(rig: Rig, cause: str) -> None:
    """A sibling must not speak while the broken connection is still closing."""
    wire = Wire(held=True)
    rig.wires(wire)
    cue = asyncio.Event()
    accepted: list[bool] = []

    async def sibling(fence: Fence) -> None:
        await cue.wait()
        accepted.append(rig.run.session.send(fence, "late cue"))

    fence = rig.run.begin(rig.tts)
    assert rig.run.session.live(fence)
    await settle()
    assert rig.run.session.spawn(fence, sibling)
    if cause == "timeout":
        await rig.clock.advance(8_000_000)
    elif cause == "rejected":
        wire.headers("500 No")
    else:
        wire.headers()
        wire.body(b"\1", end=True)
    await settle()
    cue.set()
    await settle()
    assert True not in accepted and rig.run.peer.sent == ["cancel"]
    assert rig.tts.usage == (cause != "incomplete")
    wire.drop()
    await settle()


async def test_stale_pooled_connection_is_retried_once(rig: Rig) -> None:
    one, two, three = Wire(), Wire(), Wire()
    net = rig.wires(one, two, three)
    rig.run.begin(rig.tts, HELLO, SECOND, SECOND)
    await settle()
    one.reply(b"\1\2")
    await settle()
    assert len(one.requests) == 2
    one.drop()
    await settle()
    assert net.opened == 2 and len(two.requests) == 1
    two.reply(b"\3\4")
    await settle()
    two.drop()
    await settle()
    assert net.opened == 3 and rig.run.pcm == b"\1\2\3\4"
    three.drop()
    await settle()
    assert rig.failures.reason == "speech request failed" and rig.run.peer.sent == ["cancel"]
    assert net.opened == 3


async def test_unwritten_request_is_not_reported(rig: Rig) -> None:
    one, two = Wire(), Wire()
    one.reject = two.reject = True
    rig.wires(one, two)
    rig.run.begin(rig.tts)
    await settle()
    marks = rig.run.marks()
    assert rig.failures.reason == "speech request failed"
    assert marks["requested"] is None and marks["dispatched"] is None


async def test_cancel_before_the_accepted_write_claims_no_dispatch(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    cancelled: list[bool] = []
    wire.on_write = lambda: cancelled.append(rig.run.session.peer_cancel(rig.run.fence, "ack"))
    rig.run.begin(rig.tts)
    await settle()
    marks = rig.run.marks()
    assert cancelled == [True] and wire.aborts == 1 and rig.run.peer.sent == ["ack"]
    assert marks["requested"] is None and marks["dispatched"] is None


async def overlap(rig: Rig, first: Wire, *, reuse: bool = False) -> asyncio.Event:
    """Read segment 0 slowly while segment 1 is already requested."""
    rig.run.gate.clear()
    start = asyncio.Event()
    second = Run(rig.clock)
    second.session = rig.run.session

    async def ahead(fence: Fence) -> None:
        await start.wait()
        await second.say(rig.tts, fence, SECOND)
        rig.run.parts += second.parts

    async def work(fence: Fence) -> str:
        assert rig.run.session.spawn(fence, ahead)
        await rig.run.say(rig.tts, fence)
        return "end"

    rig.run.fence = rig.run.session.start(1, work, "cancel")
    await settle()
    first.headers()
    first.body(b"\1\2", end=reuse)
    await settle()
    start.set()
    await settle()
    return start


async def test_one_fence_aborts_both_segments(rig: Rig) -> None:
    one, two = Wire(), Wire()
    rig.wires(one, two)
    await overlap(rig, one)
    assert len(two.requests) == 1 and rig.tts.usage == 2
    assert rig.run.session.peer_cancel(rig.run.fence, "ack")
    assert one.aborts == two.aborts == 1 and rig.run.marks()["dispatched"] == 1
    await settle()
    assert idle(rig.tts)


async def test_abort_still_covers_the_second_segment(rig: Rig) -> None:
    one, two = Wire(), Wire()
    rig.wires(one, two)
    await overlap(rig, one)
    one.body(end=True)
    rig.run.gate.set()
    await settle()
    assert rig.tts.usage == 1 and one.aborts == 0
    assert rig.run.session.peer_cancel(rig.run.fence, "ack")
    assert one.aborts == 0 and two.aborts == 1


async def test_finished_segment_never_kills_the_reused_connection(rig: Rig) -> None:
    wire = Wire()
    net = rig.wires(wire)
    await overlap(rig, wire, reuse=True)
    assert net.opened == 1 and len(wire.requests) == 2
    rig.run.gate.set()
    await settle()
    assert wire.aborts == 0
    wire.reply(b"\3\4")
    await settle()
    assert rig.run.pcm == b"\1\2\3\4" and rig.run.peer.sent == ["end"]


async def test_received_segment_has_nothing_to_cancel(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.gate.clear()
    fence = rig.run.begin(rig.tts)
    await settle()
    wire.reply(b"\1\2")
    await settle()
    assert rig.run.session.peer_cancel(fence, "ack")
    await settle()
    assert wire.aborts == 0 and "server_tts_cancel_dispatched" not in rig.run.session.trace.markers


async def test_peer_requested_close_does_not_linger(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers(extra="Connection: close\r\n")
    wire.body(b"\1\2", end=True)
    await settle()
    assert rig.run.parts[-1].final and wire.aborts == 1 and rig.run.peer.sent == ["end"]


@pytest.mark.parametrize("crowded", [False, True])
async def test_closing_connection_does_not_refuse_the_next_segment(rig: Rig, crowded: bool) -> None:
    """Segment 1 is open and segment 0 ends with a close when segment 2 enters at once."""
    first, second, third = Wire(held=True), Wire(), Wire()
    if crowded:
        rig.tts._slots = 2
    net = rig.wires(first, second, third)
    cue = asyncio.Event()

    async def ahead(fence: Fence) -> None:
        await cue.wait()
        await rig.run.say(rig.tts, fence, SECOND)

    async def work(fence: Fence) -> str:
        assert rig.run.session.spawn(fence, ahead)
        await rig.run.say(rig.tts, fence)
        await rig.run.say(rig.tts, fence, SECOND)
        return "end"

    fence = rig.run.session.start(1, work, "cancel")
    await settle()
    cue.set()
    await settle()
    second.headers()
    first.headers(extra="Connection: close\r\n")
    first.body(b"\1\2", end=True)
    await settle()
    # With every connection in use the next request waits for the closing one.
    assert first.aborts == 1 and not first.lost and rig.run.session.live(fence)
    assert rig.tts.usage == 3 and net.opened == (2 if crowded else 3)
    first.drop()
    await settle()
    assert rig.tts.usage == 2 and net.opened == 3
    second.body(end=True)
    third.reply(b"\3\4")
    await settle()
    assert rig.run.pcm == b"\1\2\3\4" and not rig.failures


async def test_waiting_for_a_connection_is_bounded(rig: Rig) -> None:
    rig.tts._slots = 1
    first = Wire(held=True)
    net = rig.wires(first)
    rig.run.begin(rig.tts, HELLO, SECOND)
    await settle()
    first.headers(extra="Connection: close\r\n")
    first.body(b"\1\2", end=True)
    await rig.clock.advance(RESPONSE_US - 1)
    assert not rig.run.peer.sent and rig.tts.usage == 2
    await rig.clock.advance(1)
    assert rig.run.peer.sent == ["cancel"] and net.opened == 1 and rig.tts.usage == 1
    first.drop()


async def test_retired_stream_stops_its_own_audio(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    held = asyncio.Event()

    async def work(fence: Fence) -> str:
        stream = rig.run.session.stream(fence, 2)

        async def speak(_: Fence) -> None:
            with pytest.raises(Exception, match="^speech expired$"):
                await rig.run.say(rig.tts, stream)

        assert rig.run.session.spawn(fence, speak)
        await held.wait()
        assert rig.run.session.retire(stream)
        wire.body(b"\3\4")
        return "end"

    rig.run.session.start(1, work, "cancel")
    await settle()
    wire.headers()
    wire.body(b"\1\2")
    await settle()
    held.set()
    await settle()
    assert rig.run.pcm == b"\1\2" and wire.aborts == 1 and rig.run.peer.sent == ["end"]


async def test_foreign_hook_stops_before_the_request(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)

    async def work(fence: Fence) -> str:
        assert rig.run.session.on_cancel(fence, "tts", lambda _: None)
        await rig.run.say(rig.tts, fence)
        return "end"

    rig.run.session.start(1, work, "cancel")
    await settle()
    assert not wire.requests and wire.aborts == 1 and rig.run.peer.sent == ["cancel"]


# Name lookup


async def test_stalled_lookup_has_one_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups = 0

    async def stall(*args: object, **kwargs: object) -> list[ResolveResult]:
        nonlocal lookups
        lookups += 1
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(ThreadedResolver, "resolve", stall)
    clock = Clock()
    run = Run(clock)
    leave = asyncio.Event()

    async def service() -> None:
        async with open_azure(CONFIG, VOICE, clock) as tts, run.session.open():
            for turn in (1, 2, 3):
                fence = run.begin(tts, turn=turn)
                await settle()
                assert run.session.peer_cancel(fence, "ack")
                await settle()
                assert lookups == 1 and idle(tts) and run.marks()["stopped"] == 1
                assert run.marks()["dispatched"] is None and not run.peer.closed
            run.begin(tts, turn=4)
            await clock.advance(8_000_000)
            assert run.peer.sent[-1] == "cancel" and idle(tts)
            leave.set()

    # Closing the service does not wait for the native lookup either.
    task = asyncio.create_task(service())
    try:
        while not leave.is_set() and not task.done():
            await settle()
        await settle()
        assert task.done()
    finally:
        task.cancel()
    await task


async def test_lookup_result_is_shared_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = ResolveResult(
        hostname="example.invalid", host="127.0.0.1", port=443, family=2, proto=0, flags=0
    )
    ready = asyncio.Event()
    outcomes: list[object] = [OSError(CONFIG.key), [answer]]

    async def lookup(*args: object, **kwargs: object) -> object:
        outcome = outcomes.pop(0)
        await ready.wait()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(ThreadedResolver, "resolve", lookup)
    async with asyncio.TaskGroup() as jobs:
        resolver = Resolver(jobs)
        waiting = [
            asyncio.ensure_future(resolver.resolve("example.invalid", 443)) for _ in range(3)
        ]
        await settle()
        assert len(outcomes) == 1
        waiting.pop().cancel()
        results = asyncio.gather(*waiting, return_exceptions=True)
        ready.set()
        for error in await results:
            assert isinstance(error, OSError) and str(error) == "lookup failed"
        first = await resolver.resolve("example.invalid")
        assert first == [answer] and not outcomes
        resolver.cancel()


async def test_two_services_do_not_share_state(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, one, two = Clock(), Wire(), Wire()
    Net(monkeypatch, one, two)
    a, b = Run(clock), Run(clock)
    async with open_azure(CONFIG, VOICE, clock) as tts, a.session.open(), b.session.open():
        for run, wire, data in ((a, one, b"\1\2"), (b, two, b"\3\4")):
            run.begin(tts)
            await settle()
            wire.headers()
            wire.body(data)
        await settle()
        assert a.session.peer_cancel(a.fence, "ack")
        await settle()
        two.body(b"\5\6", end=True)
        await settle()
        assert a.pcm == b"\1\2" and b.pcm == b"\3\4\5\6" and b.peer.sent == ["end"]
        assert two.aborts == 0
