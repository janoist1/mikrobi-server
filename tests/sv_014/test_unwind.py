"""Every failure fences first. Then the turn unwinds without waiting for the transport."""

import asyncio
import gc

import pytest
from aiohttp import ClientTimeout, TCPConnector, ThreadedResolver
from aiohttp.abc import ResolveResult
from aiohttp.client_proto import ResponseHandler

from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.gateway import client
from mikrobi.providers.gateway.client import TOTAL_US, GatewayError, open_gateway
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import Clock, settle
from tests.sv_005.service import Service
from tests.sv_014.test_gateway import CONFIG, GOOD, Run
from tests.sv_014.test_teardown import HEAD, SilentPeer

pytestmark = pytest.mark.asyncio
BAD_EVENT = b"9\r\ndata: {\n\n\r\n"


@pytest.mark.parametrize(
    "reply",
    [
        HEAD + BAD_EVENT,
        HEAD + b"not a chunk\r\n",
        HEAD.replace(b"200 OK", b"500 No"),
        HEAD.replace(b"event-stream", b"html"),
        b"garbage\r\n\r\n",
    ],
    ids=["event", "chunk", "status", "type", "head"],
)
async def test_terminal_reply_fences_before_transport_abort(
    monkeypatch: pytest.MonkeyPatch, reply: bytes
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    cue = asyncio.Event()
    live: list[bool] = []

    def abort() -> None:
        live.append(run.session.live(run.fence))
        peer.closing = True
        cue.set()

    async def sibling(f: Fence) -> None:
        await cue.wait()
        run.session.send(f, "late cue")

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        return peer.protocol

    monkeypatch.setattr(peer, "abort", abort)
    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        assert run.session.on_cancel(run.fence, "asr", lambda _: None)
        await settle()
        assert run.session.spawn(run.fence, sibling)
        await settle()
        try:
            peer.protocol.data_received(reply)
            await settle()
            marks = run.session.trace.markers
            assert live == [False] and run.peer.sent == ["cancel"] and run.error
            assert marks["server_model_cancel_dispatched"] == 1
            assert marks["server_cancel_dispatch_complete"] == 1
            assert "timeouts" not in run.session.trace.counters
        finally:
            peer.protocol.connection_lost(None)
            await settle()
        assert not gateway._active


async def slow_passes(clock: Clock, count: int) -> None:
    """Charge 10 ms to every ready-queue pass, then fire the timers that came due."""
    for _ in range(count):
        await asyncio.sleep(0)
        clock.now += 10_000
        for due, _, waiter in clock._waiting:
            if due <= clock.now and not waiter.done():
                waiter.set_result(None)


@pytest.mark.parametrize(
    "phase,cause",
    [
        *((phase, cause) for phase in ("dns", "connect") for cause in ("owner", "timer")),
        *((phase, cause) for phase in ("headers", "body") for cause in ("owner", "timer", "reply")),
    ],
)
async def test_slow_passes_keep_the_acknowledgement_window(
    monkeypatch: pytest.MonkeyPatch, phase: str, cause: str
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    answer = stall_network(monkeypatch, peer, phase)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        if phase == "body":
            peer.headers()
            await settle()
        if cause == "timer":
            clock.now = TOTAL_US - 10_000
            await slow_passes(clock, 2)
        elif cause == "owner":
            assert run.session.cancel(run.fence, "cancel")
        else:
            peer.protocol.data_received(b"garbage\r\n\r\n" if phase == "headers" else BAD_EVENT)
            await slow_passes(clock, 1)
        await slow_passes(clock, 5)
        sent = bool(peer.posts)
        assert sent is (phase in ("headers", "body"))
        assert run.peer.sent == ["cancel"] and not run.peer.closed
        assert run.session.acknowledge(run.fence) and await run.session.settled()
        # The peer never reported loss, so only the service still waits.
        assert bool(gateway._active) is sent and peer.aborts == sent
        peer.protocol.connection_lost(None)
        answer.set()
        await settle()
        assert not gateway._active


def stall_network(patch: pytest.MonkeyPatch, peer: SilentPeer, phase: str) -> asyncio.Event:
    """Stop at a real aiohttp suspension: lookup, a two-address TCP connect or the reply."""

    answer = asyncio.Event()

    async def stall(*args: object, **kwargs: object) -> None:
        await answer.wait()
        raise OSError

    async def lookup(*args: object, **kwargs: object) -> list[ResolveResult]:
        return [
            ResolveResult(
                hostname="example.invalid", host=host, port=443, family=2, proto=0, flags=0
            )
            for host in ("127.0.0.1", "127.0.0.2")
        ]

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        return peer.protocol

    if phase in ("headers", "body"):
        patch.setattr(TCPConnector, "_create_connection", connect)
    else:
        patch.setattr(ThreadedResolver, "resolve", stall if phase == "dns" else lookup)
        patch.setattr(asyncio.get_running_loop(), "sock_connect", stall)
    return answer


async def test_service_exit_owns_reclamation_after_success(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """[DONE] without the final chunk aborts the connection but not the answer."""
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peers = [SilentPeer()]
    stall_network(monkeypatch, peers[0], "body")

    async def serve() -> None:
        peer = peers[0]
        async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
            run.begin(gateway)
            await settle()
            peer.headers()
            peer.body(GOOD)
            await settle()
            assert run.calls == () and run.peer.sent == ["end"] and run.text == ["Felhő"]
            assert await run.session.settled()
            assert peer.aborts == 1 and gateway._active

    server = asyncio.create_task(serve())
    await settle()
    assert not server.done()
    peers.pop().protocol.connection_lost(ConnectionResetError())
    await server
    # An unread loss would be logged when the connection is collected.
    monkeypatch.undo()
    del server
    gc.collect()
    assert not caplog.records


@pytest.mark.parametrize("headers", [False, True])
async def test_provider_disconnect_has_nothing_left_to_cancel(
    monkeypatch: pytest.MonkeyPatch, headers: bool
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    stall_network(monkeypatch, peer, "body")
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        if headers:
            peer.headers()
            await settle()
        peer.protocol.connection_lost(ConnectionResetError())
        await settle()
        assert run.error and run.peer.sent == ["cancel"] and not gateway._active
        # Never claim a dispatch that no transport carried.
        marks = run.session.trace.markers
        assert marks["server_model_cancel_dispatched"] is None
        assert marks["server_cancel_dispatch_complete"] is None
        assert service.directory.inspect_device_usage("sim").used == 1 + ATTEMPT_UNITS


@pytest.mark.parametrize("cause", ["timer", "read", "event"])
async def test_caller_cannot_outlive_a_failed_attempt(
    monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    stall_network(monkeypatch, peer, "body")
    continued: list[str] = []

    async def work(f: Fence) -> str:
        assert run.scope is not None
        try:
            await gateway.stream(run.session, f, Prompt(run.scope, f, "x"), run.emit)
        except GatewayError:
            await clock.delay(5_000_000)
            continued.append("apology")
        return "end"

    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        fence = run.session.start(1, work, "cancel")
        await settle()
        peer.headers()
        await settle()
        if cause == "timer":
            await clock.advance(TOTAL_US)
        elif cause == "read":
            peer.protocol._on_read_timeout()
        else:
            peer.protocol.data_received(BAD_EVENT)
        await clock.advance(200_000)
        assert run.peer.sent == ["cancel"] and not run.peer.closed and not continued
        assert run.session.trace.counters.get("timeouts", 0) == (cause != "event")
        assert run.session.acknowledge(fence) and await run.session.settled()
        peer.protocol.connection_lost(None)


@pytest.mark.parametrize("phase", ["dns", "connect", "headers", "body"])
async def test_configured_limits_end_a_stalled_attempt(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    """Real loop timers with short limits. The virtual deadline never comes."""
    waits = phase in ("dns", "connect")
    limits = ClientTimeout(total=30, connect=0.02 if waits else 30, sock_read=30 if waits else 0.02)
    monkeypatch.setattr(client, "LIMITS", limits)
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    stall_network(monkeypatch, peer, phase)
    fenced = asyncio.Event()
    async with (
        asyncio.timeout(2),
        open_gateway(CONFIG, service.access, clock) as gateway,
        run.session.open(),
    ):
        run.begin(gateway)
        assert run.session.on_cancel(run.fence, "asr", lambda _: fenced.set())
        await settle()
        if phase == "body":
            peer.headers()
        await fenced.wait()
        await settle()
        assert str(run.error) == "gateway timeout" and run.peer.sent == ["cancel"]
        assert run.session.trace.counters["timeouts"] == 1
        assert bool(peer.posts) is not waits
        peer.protocol.connection_lost(None)


async def test_slow_lookup_blocks_only_until_it_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "LIMITS", ClientTimeout(total=30, connect=0.02))
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    answers: list[asyncio.Event] = []

    async def lookup(*args: object, **kwargs: object) -> None:
        answers.append(asyncio.Event())
        await answers[-1].wait()
        raise OSError

    async def attempt(gateway: client.Gateway, number: int) -> None:
        fenced = asyncio.Event()
        run.begin(gateway, number)
        assert run.session.on_cancel(run.fence, "asr", lambda _: fenced.set())
        await fenced.wait()
        await settle()
        assert run.session.acknowledge(run.fence) and await run.session.settled()

    monkeypatch.setattr(ThreadedResolver, "resolve", lookup)
    async with asyncio.timeout(2):
        async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
            await attempt(gateway, 1)
            await attempt(gateway, 2)
            assert len(answers) == 1
            answers[0].set()
            await settle()
            await attempt(gateway, 3)
            assert len(answers) == 2
        # Exit did not wait for the second lookup, which never answers.


async def test_complete_reply_on_a_closing_connection_is_tracked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    stall_network(monkeypatch, peer, "body")
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        peer.protocol.data_received(HEAD.replace(b"\r\n\r\n", b"\r\nConnection: close\r\n\r\n"))
        peer.body(GOOD, end=True)
        await settle()
        assert run.calls == () and run.peer.sent == ["end"]
        assert peer.aborts == 1 and gateway._active
        peer.protocol.connection_lost(None)
        await settle()
        assert not gateway._active
