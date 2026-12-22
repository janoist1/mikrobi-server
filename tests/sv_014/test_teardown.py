"""Use the real aiohttp writer and parser with a silent, socket-free TLS peer."""

import asyncio
from typing import Any

import pytest
from aiohttp import TCPConnector, ThreadedResolver
from aiohttp.client_proto import ResponseHandler

from mikrobi.providers.gateway.client import TOTAL_US, open_gateway
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import Clock, settle
from tests.sv_005.service import Service
from tests.sv_014.test_gateway import CONFIG, DONE, GOOD, TEXT, TOOLS, Rig, Run, delta, start

pytestmark = pytest.mark.asyncio
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"


@pytest.mark.parametrize("raises", [False, True])
async def test_backpressure_fences_before_timer_join(
    monkeypatch: pytest.MonkeyPatch, raises: bool
) -> None:
    rig = Rig(monkeypatch)
    run = rig.run
    ready = asyncio.Event()
    accepted: list[bool] = []

    async def sibling(f: Fence) -> None:
        await ready.wait()
        accepted.append(run.session.send(f, "cue"))

    def reject(f: Fence, text: str) -> bool:
        ready.set()
        if raises:
            raise BufferError
        return False

    monkeypatch.setattr(run, "emit", reject)
    async with rig.open() as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        assert run.session.spawn(run.fence, sibling)
        await settle()
        rig.response.send(TEXT)
        await settle()
        assert ready.is_set()
        assert True not in accepted
        assert run.peer.sent == ["cancel"]


class SilentPeer(asyncio.Transport):
    """Graceful shutdown never finishes. The test drives local connection_lost after abort."""

    def __init__(self) -> None:
        super().__init__()
        self.protocol = ResponseHandler(asyncio.get_running_loop())
        self.closing = False
        self.aborts = 0
        self.posts = 0
        self.protocol.connection_made(self)

    def is_closing(self) -> bool:
        return self.closing

    def write(self, data: Any) -> None:
        self.posts += 1

    def writelines(self, lines: Any) -> None:
        self.posts += 1

    def close(self) -> None:
        self.closing = True

    def abort(self) -> None:
        self.closing = True
        self.aborts += 1

    def headers(self) -> None:
        self.protocol.data_received(HEAD)

    def body(self, data: bytes, *, end: bool = False) -> None:
        frame = f"{len(data):x}\r\n".encode() + data + b"\r\n"
        self.protocol.data_received(frame + (b"0\r\n\r\n" if end else b""))


@pytest.mark.parametrize("headers", [False, True])
async def test_tls_abort_holds_capacity_until_connection_lost(
    monkeypatch: pytest.MonkeyPatch, headers: bool
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        return peer.protocol

    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        assert peer.posts and run.session.live(run.fence)
        if headers:
            peer.headers()
            await settle()
        assert run.session.peer_cancel(run.fence, "ack")
        try:
            await clock.advance(10_000)
            assert peer.aborts == 1
            assert gateway._active
            assert run.session.trace.markers["server_model_cancel_dispatched"] == 1
            assert run.session.trace.markers["server_abort_local_work_stopped"] == 1
            # The turn is over, but the household still owns its slot.
            run.begin(gateway, 2)
            await settle()
            assert run.error and peer.posts == 1
        finally:
            peer.protocol.connection_lost(None)
            await settle()
        assert not gateway._active


async def test_stalled_dns_does_not_dispatch_or_multiply(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    pending = asyncio.Event()
    lookups = 0

    async def resolve(*args: object, **kwargs: object) -> None:
        nonlocal lookups
        lookups += 1
        await pending.wait()
        raise OSError

    monkeypatch.setattr(ThreadedResolver, "resolve", resolve)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        try:
            for number in (1, 2, 3):
                run.begin(gateway, number)
                await settle()
                assert lookups == 1 and run.session.live(run.fence)
                assert run.session.peer_cancel(run.fence, "ack")
                await clock.advance(101_000)
                assert await run.session.settled()
                marks = run.session.trace.markers
                assert marks.get("server_model_cancel_dispatched") is None
                assert marks.get("server_reply_dispatched") is None
                assert marks.get("server_cancel_dispatch_complete") is None
                assert service.directory.inspect_device_usage("sim").used == 1
        finally:
            pending.set()
            await settle()


@pytest.mark.parametrize("headers", [True, False])
async def test_abort_dispatch_and_reuse(monkeypatch: pytest.MonkeyPatch, headers: bool) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    first, second = SilentPeer(), SilentPeer()
    peers = iter((first, second))

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        return next(peers).protocol

    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        if headers:
            first.headers()
            first.body(delta(tool_calls=[start("{}")]))
            await settle()
        else:
            first.headers()
        first.body(TOOLS + DONE)
        assert run.session.cancel(run.fence, "cancel")
        assert run.session.peer_cancel(run.fence, "ack")
        assert first.aborts == 1
        first.protocol.connection_lost(None)
        await settle()
        assert run.peer.sent == ["cancel", "ack"] and run.calls is None and run.error is None
        assert run.session.acknowledge(run.fence)
        assert await run.session.settled()
        marks = run.session.trace.markers
        assert (
            marks["server_model_cancel_dispatched"] == marks["server_abort_local_work_stopped"] == 1
        )
        assert marks["server_model_cancel_completed"] is None
        assert service.directory.inspect_device_usage("sim").reserved == 0
        run.begin(gateway, 2)
        await settle()
        second.headers()
        second.body(GOOD, end=True)
        await settle()
        second.protocol.connection_lost(None)
        assert second.aborts == 0 and run.calls == () and run.text == ["Felhő"]
        assert clock.pending == 0


@pytest.mark.parametrize("error", [TimeoutError, OSError])
async def test_lookup_failures_have_one_owner(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    attempts = 0

    async def lookup(*args: object, **kwargs: object) -> None:
        nonlocal attempts
        attempts += 1
        raise error

    monkeypatch.setattr(ThreadedResolver, "resolve", lookup)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        for number in (1, 2):
            run.begin(gateway, number)
            await settle()
            assert run.error and run.session.acknowledge(run.fence)
            assert await run.session.settled()
            assert service.directory.inspect_device_usage("sim").used == 1
        assert attempts == (1 if error is TimeoutError else 2)


async def test_resolver_shares_one_result_between_waiters(monkeypatch: pytest.MonkeyPatch) -> None:
    from aiohttp.abc import ResolveResult

    from mikrobi.providers.gateway.resolver import Resolver

    ready = asyncio.Event()
    entered = 0
    answer = ResolveResult(
        hostname="example.invalid", host="127.0.0.1", port=443, family=2, proto=0, flags=0
    )

    async def lookup(*args: object, **kwargs: object) -> list[ResolveResult]:
        nonlocal entered
        entered += 1
        await ready.wait()
        return [answer]

    monkeypatch.setattr(ThreadedResolver, "resolve", lookup)
    async with asyncio.TaskGroup() as jobs:
        resolver = Resolver(jobs)
        first = jobs.create_task(resolver.resolve("example.invalid", 443))
        second = jobs.create_task(resolver.resolve("example.invalid", 443))
        await settle()
        assert entered == 1
        ready.set()
    assert first.result() == second.result() == [answer]
    assert first.result() is not second.result()


async def test_late_connection_lost_keeps_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        return peer.protocol

    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        assert run.session.peer_cancel(run.fence, "ack")
        await clock.advance(110_000)
        assert peer.aborts == 1 and gateway._active and not run.peer.closed
        assert await run.session.settled()
        peer.protocol.connection_lost(ConnectionResetError())
        await settle()
        assert not gateway._active


async def test_conflict_after_connect_aborts_before_send(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    live: list[bool] = []

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        assert run.session.on_cancel(run.fence, "model", lambda _: None)
        return peer.protocol

    monkeypatch.setattr(peer, "abort", lambda: live.append(run.session.live(run.fence)))
    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        try:
            assert live == [False] and not peer.posts
            assert run.session.trace.markers["server_reply_dispatched"] is None
        finally:
            peer.protocol.connection_lost(None)
            await settle()
        assert run.error and service.directory.inspect_device_usage("sim").used == 1


@pytest.mark.parametrize("source", ["timer", "ready", "read", "headers"])
async def test_timeout_fences_before_transport_join(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    cue = asyncio.Event()

    async def sibling(f: Fence) -> None:
        await cue.wait()
        run.session.send(f, "late cue")

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        return peer.protocol

    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        assert run.session.on_cancel(run.fence, "asr", lambda _: None)
        if source != "headers":
            peer.headers()
        assert run.session.spawn(run.fence, sibling)
        await settle()
        try:
            await trigger_timeout(peer, clock, source)
            cue.set()
            await clock.advance(10_000)
            assert peer.aborts == 1 and gateway._active
            assert run.peer.sent == ["cancel"]
            marks = run.session.trace.markers
            assert marks["server_abort_received"] == clock.now - 10_000 + 1
            assert marks["server_abort_turn_fenced"] == marks["server_abort_received"]
            assert marks["server_model_cancel_dispatched"] == marks["server_abort_received"]
            assert marks["server_cancel_dispatch_complete"] == marks["server_abort_received"]
            assert marks["server_abort_local_work_stopped"] == marks["server_abort_received"]
            assert run.session.trace.counters["timeouts"] == 1
        finally:
            peer.protocol.connection_lost(None)
            await settle()
        assert not gateway._active and not run.text
        assert service.directory.inspect_device_usage("sim").used == ATTEMPT_UNITS + 1


async def trigger_timeout(peer: SilentPeer, clock: Clock, source: str) -> None:
    if source == "timer":
        await clock.advance(TOTAL_US)
    elif source == "ready":
        clock.now = TOTAL_US
        peer.body(TEXT)
    else:
        peer.protocol._on_read_timeout()
    await settle()


@pytest.mark.parametrize("failure", ["closing", "rejected"])
async def test_zero_post_bytes_leave_usage_and_dispatch_unset(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()

    def reject(data: object) -> None:
        raise ConnectionResetError

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        if failure == "closing":
            peer.close()
        else:
            monkeypatch.setattr(peer, "write", reject)
            monkeypatch.setattr(peer, "writelines", reject)
        return peer.protocol

    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        assert run.session.on_cancel(run.fence, "asr", lambda _: None)
        await settle()
        peer.protocol.connection_lost(None)
        await settle()
        assert run.error and peer.posts == 0 and not gateway._active
        # An unsent request needs no cancellation and must not block the aggregate.
        assert "server_model_cancel_dispatched" not in run.session.trace.markers
        assert run.session.trace.markers["server_cancel_dispatch_complete"] == 1
        usage = service.directory.inspect_device_usage("sim")
        assert (
            run.session.trace.markers["server_reply_dispatched"],
            usage.used,
            usage.reserved,
        ) == (None, 1, 0)


async def test_dispatch_at_accepted_write_before_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, service = Clock(), Service(device=100_000, household=100_000)
    run = Run(service, clock, service.admitted("sim"))
    peer = SilentPeer()
    before: list[int | None] = []

    def accept(data: object) -> None:
        before.append(run.session.trace.markers["server_reply_dispatched"])
        clock.now += 71
        peer.posts += 1

    async def connect(*args: object, **kwargs: object) -> ResponseHandler:
        return peer.protocol

    monkeypatch.setattr(peer, "write", accept)
    monkeypatch.setattr(peer, "writelines", accept)
    monkeypatch.setattr(TCPConnector, "_create_connection", connect)
    async with open_gateway(CONFIG, service.access, clock) as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        try:
            assert before == [None] and peer.posts == 1
            assert run.session.trace.markers["server_reply_dispatched"] == 72
        finally:
            run.session.peer_cancel(run.fence, "ack")
            peer.protocol.connection_lost(None)
            await settle()
        assert service.directory.inspect_device_usage("sim").used == 1 + ATTEMPT_UNITS
