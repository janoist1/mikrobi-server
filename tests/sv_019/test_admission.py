"""One loop, independent native authorities, synthetic directory and virtual time."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from mikrobi.adapters.v1.hello.admission import Handshake, native
from mikrobi.adapters.v1.hello.negotiation import Selection, Server
from mikrobi.identity.admission import AccessControl, Denial, DeviceListener, Limits
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Clocks, Device, Directory, Household
from mikrobi.identity.principals import Board
from mikrobi.identity.quotas import Quota
from mikrobi.sessions.core.ports import Fence, Frame
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import Peer
from tools.schema.validator import Schema

pytestmark = pytest.mark.asyncio
ROUTE = "/mikrobi/v1/"
CORE = ["half_duplex", "cancel", "playout"]
HELLO = dict(
    type="hello",
    v=1,
    board="sim",
    minor=0,
    build="b",
    caps=CORE + ["tools"],
    up=[20, 60],
    down=[60],
    max_payload=512,
)
SIM = json.dumps(HELLO)
SCHEMA = Schema(json.loads(Path("contracts/schema/control.schema.json").read_bytes()))


class Rig:
    def __init__(self, *, slots: int = 2, units: int = 10) -> None:
        self.clock = Clock()
        self.utc = 100
        self.directory = Directory(
            Clocks(utc_ms=lambda: self.utc, monotonic_ms=lambda: self.clock.now // 1000)
        )
        self.access = AccessControl(self.directory, Limits(slots, 0, Quota(0), 0, 1))
        self.names = 0
        self.transport: Peer | None = None
        self.ends: list[tuple[str, int]] = []
        self.accepted: list[int] = []  # When each 101 was written.
        for board in Board:
            features = frozenset({"tools"}) if board is Board.T25S else frozenset[str]()
            self.directory.put_household(Household(board, features, Quota(units)))
            self.directory.put_device(Device(board, board, board, board, Quota(units)))
            self.directory.enroll(
                board, board, Credential(Digest.of("fixture-" + board), 1, 0, 200)
            )

    def issue(self) -> str:
        self.names += 1
        return f"s{self.names}"

    def finish(self, text: str, code: int) -> None:
        self.ends.append((text, code))
        if self.transport:
            self.transport.abort(code)

    def upgrade(self, peer: Handshake | Denial) -> Denial | None:
        assert isinstance(peer, Handshake)
        return peer.upgrade(lambda: self.accepted.append(self.clock.now))

    def connect(
        self,
        *,
        board: Board = Board.SIM,
        claim: str = "sim",
        method: str = "GET",
        target: str = ROUTE,
        secure: bool = True,
        upgrade: str = "WebSocket",
        protocol: str = "mikrobi.v1",
        extra: tuple[str, str] = ("irrelevant", ""),
    ) -> AbstractAsyncContextManager[Handshake | Denial]:
        listener = DeviceListener(board + ".test", frozenset({board}))
        headers = [
            ("Host", listener.authority),
            ("Upgrade", upgrade),
            ("Sec-WebSocket-Protocol", protocol),
            ("Authorization", "Bearer fixture-" + claim),
            extra,
        ]
        return native(
            self.access,
            listener,
            method,
            target,
            headers,
            secure=secure,
            clock=self.clock,
            server=Server(frozenset(CORE + ["tools"])),
            new_sid=self.issue,
            utc_ms=lambda: self.utc,
            finish=self.finish,
        )

    @asynccontextmanager
    async def connected(self, **options: Any) -> AsyncIterator[Handshake]:
        async with self.connect(**options) as peer:
            assert isinstance(peer, Handshake) and self.upgrade(peer) is None
            yield peer

    def rejected(self, code: str, close: int, sid: str | None = None) -> None:
        assert len(self.ends) == 1
        text, number = self.ends[0]
        expected = dict(type="error", v=1, code=code, fatal=True)
        if sid:
            expected["sid"] = sid
        assert number == close and json.loads(text) == expected
        assert SCHEMA.matches(json.loads(text), "S")


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"method": "POST"}, 404),
        ({"target": "/mikrobi/v2/"}, 404),
        ({"target": ROUTE + "demo/"}, 404),
        ({"extra": ("Host", "sim.test")}, 404),
        ({"secure": False}, 404),
        ({"target": ROUTE + "?", "protocol": ""}, 400),
        ({"target": ROUTE + "?x"}, 400),
        ({"protocol": "mikrobi.v10", "claim": "none"}, 426),
        ({"protocol": "Mikrobi.v1"}, 426),
        ({"upgrade": "other"}, 426),
        ({"extra": ("Sec-WebSocket-Extensions", "permessage-deflate")}, 426),
        ({"claim": "unknown"}, 401),
        ({"extra": ("Authorization", "")}, 401),
        ({"board": Board.T25S}, 403),
        ({"claim": "t25s"}, 403),
    ],
)
async def test_http_denials(change: dict[str, Any], status: int) -> None:
    rig = Rig()
    before = rig.access.inspect_usage()
    async with rig.connect(**change) as result:
        assert isinstance(result, Denial) and result.status == status
        assert rig.access.inspect_usage() == before
        assert not rig.ends and rig.names == rig.clock.pending == 0
        for board in Board:
            assert rig.directory.inspect_household_usage(board).free == 10
            assert rig.directory.inspect_device_usage(board).free == 10


@pytest.mark.parametrize("status", [401, 409, 429, 503])
async def test_expiry_binding_and_capacity(status: int) -> None:
    rig = Rig(slots=0 if status == 503 else 1, units=0 if status == 429 else 10)
    if status == 401:
        rig.utc = 200
    if status == 409:
        rig.directory.put_device(Device("other", "sim", "sim", Board.SIM, Quota(10)))
    async with rig.connect() as result:
        if status == 503:  # A replacement would need no slot, so only the 101 knows.
            result = rig.upgrade(result) or result
        assert isinstance(result, Denial) and result.status == status
        assert not rig.accepted
        assert result.retry_after_s == (5 if status in {429, 503} else None)
        assert rig.access.inspect_usage().device_slots.reserved == rig.names == 0


async def test_native_scope_and_commit() -> None:
    rig = Rig()
    async with (
        rig.connected(protocol="other, mikrobi.v1") as sim,
        rig.connected(board=Board.T25S, claim="t25s") as robot,
    ):
        assert isinstance(sim, Handshake) and isinstance(robot, Handshake)
        for peer, board, caps in ((sim, "sim", CORE), (robot, "t25s", CORE + ["tools"])):
            assert peer.subprotocol == "mikrobi.v1"
            ack = peer.receive(json.dumps(HELLO | {"board": board, "household": "ignored"}))
            assert ack and json.loads(ack)["caps"] == caps
            assert peer.opened is None
            socket = Peer()
            assert await peer.send_ack(socket)
            assert socket.sent == [ack] and not await peer.send_ack(socket)
            profile = peer.opened
            assert profile and profile.wire() == ack
            assert rig.access.is_current(peer.admission)
        assert rig.names == 2 and sim.opened != robot.opened
        await rig.clock.advance(6_000_000)
        assert not rig.ends
    assert rig.access.inspect_usage().device_slots.reserved == rig.clock.pending == 0
    assert not sim.check() and not robot.check()


@pytest.mark.parametrize(
    ("frame", "code", "close"),
    [
        (b"binary", "invalid_control", 1002),
        ("{}", "invalid_control", 1002),
        (json.dumps(HELLO | {"board": "web"}), "policy", 1008),
        (json.dumps(HELLO | {"board": "t25s"}), "policy", 1008),
        (json.dumps(HELLO | {"board": "other"}), "policy", 1008),
        (json.dumps(HELLO | {"v": 2}), "unsupported_profile", 1002),
        (json.dumps(HELLO | {"max_payload": 1276}), "unsupported_profile", 1002),
        (json.dumps(HELLO | {"caps": CORE + ["bad!"]}), "invalid_control", 1002),
        (" " * 8193, "too_large", 1009),
    ],
)
async def test_terminal_denial(frame: str | bytes, code: str, close: int) -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(frame) is None
        assert not rig.access.is_current(peer.admission)
        assert peer.receive(SIM) is None
        assert not await peer.send_ack(Peer())
        assert peer.opened is None and rig.names == 0
        assert rig.directory.inspect_device_usage("sim").used == 1
        assert not rig.access.inspect_usage().device_slots.reserved
    rig.rejected(code, close)


async def test_silent_timeout() -> None:
    rig = Rig()
    rig.clock.now = 1234
    async with rig.connected() as peer:
        await rig.clock.advance(4_999_999)
        assert peer.check() and not rig.ends
        await rig.clock.advance(1)
        rig.rejected("invalid_control", 1002)
        assert peer.receive(SIM) is None and not peer.check()


async def test_delayed_timer_at_equality() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        rig.clock.now = 5_000_000
        assert peer.receive(SIM) is None and rig.names == 0
    rig.rejected("invalid_control", 1002)


async def test_last_microsecond_and_write_window() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        await rig.clock.advance(4_999_999)
        assert peer.receive(SIM)
        socket = Peer()
        socket.ready.clear()
        sending = asyncio.create_task(peer.send_ack(socket))
        await rig.clock.advance(249_999)
        socket.ready.set()
        assert await sending
        await rig.clock.advance(1)
        assert peer.opened and not rig.ends


async def test_blocked_ack() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        socket = Peer()
        socket.ready.clear()
        sending = asyncio.create_task(peer.send_ack(socket))
        await rig.clock.advance(250_000)
        rig.rejected("overload", 1013)
        socket.ready.set()
        assert not await sending and not socket.sent
        assert peer.opened is None
    rig.rejected("overload", 1013)


@pytest.mark.parametrize("committed", [False, True])
async def test_repeated_hello(committed: bool) -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        if committed:
            assert await peer.send_ack(Peer())
        assert peer.receive(SIM) is None
        assert peer.opened is None
    rig.rejected("invalid_control", 1002, "s1" if committed else None)


async def test_replacement_at_commit() -> None:
    rig = Rig(slots=1)
    async with rig.connected() as old:
        assert old.receive(SIM)
        socket = Peer()
        socket.ready.clear()
        sending = asyncio.create_task(old.send_ack(socket))
        await settle()
        async with rig.connect(claim="other") as denied:
            assert isinstance(denied, Denial) and old.check()
        async with rig.connected() as new:
            socket.ready.set()
            assert not await sending and not socket.sent
            assert old.opened is None
            assert new.receive(SIM) and await new.send_ack(Peer())
            assert new.opened and new.opened.sid == "s2"
            assert rig.access.inspect_usage().device_slots.reserved == 1
    rig.rejected("policy", 1008)


async def test_revocation_at_write() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        rig.directory.revoke("sim")
        assert not await peer.send_ack(Peer())
        assert peer.opened is None
    rig.rejected("policy", 1008)


async def test_transport_cancellation() -> None:
    rig = Rig()

    async def hold() -> None:
        async with rig.connected() as peer:
            assert peer.receive(SIM)
            socket = Peer()
            socket.drained.clear()
            await peer.send_ack(socket)

    owner = asyncio.create_task(hold())
    await settle()
    assert rig.clock.pending == 1
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert rig.clock.pending == rig.access.inspect_usage().device_slots.reserved == 0


async def test_commit_does_not_disarm_drain() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert not await peer.send_ack(Peer())
        assert peer.receive(SIM.encode(), raw_text=True)
        rig.transport = socket = Peer()
        socket.ready.clear()
        socket.drained.clear()
        sending = asyncio.create_task(peer.send_ack(socket))
        await rig.clock.advance(200_000)
        socket.ready.set()
        await rig.clock.advance(49_999)
        assert peer.opened is not None
        await rig.clock.advance(1)
        assert socket.closed == [1013]
        rig.rejected("overload", 1013, "s1")
        assert not await sending and peer.opened is None
    rig.rejected("overload", 1013, "s1")


async def test_invalid_text_bytes() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(b'{"x":"\xc3("}', raw_text=True) is None
    rig.rejected("invalid_control", 1007)


async def test_binary_during_ack() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        assert peer.receive(b"media") is None
        assert not await peer.send_ack(Peer())
    rig.rejected("invalid_control", 1002)


async def test_revocation_while_101_is_written() -> None:
    rig = Rig()
    async with rig.connect() as peer:
        assert isinstance(peer, Handshake)

        def write() -> None:
            rig.directory.revoke("sim")
            assert peer.receive(SIM) is None and not rig.ends

        assert peer.upgrade(write) is None
        assert peer.receive(SIM) is None and rig.names == 0
        rig.rejected("policy", 1008)
    assert rig.access.inspect_usage().device_slots.reserved == rig.clock.pending == 0
    assert rig.directory.inspect_device_usage("sim").free == 10


@pytest.mark.parametrize("sid", ["s1", ""])
async def test_reentrant_refusal_is_terminal(monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    rig = Rig()

    def second_input() -> str:
        assert peer.receive(b"media") is None
        return sid

    monkeypatch.setattr(rig, "issue", second_input)
    async with rig.connected() as peer:
        assert peer.receive(SIM) is None
        assert not peer.check()
    rig.rejected("invalid_control", 1002)


async def test_expired_write_before_timer_runs() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        socket = Peer()
        socket.ready.clear()
        sending = asyncio.create_task(peer.send_ack(socket))
        await settle()
        rig.clock.now += 250_000
        socket.ready.set()
        assert not await sending and not socket.sent
        assert peer.opened is None
    rig.rejected("overload", 1013)


async def test_denial_does_not_spend_last_upgrade() -> None:
    rig = Rig(slots=1, units=1)
    async with rig.connect(protocol="mikrobi.v2") as refusal:
        assert isinstance(refusal, Denial) and refusal.status == 426
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        assert await peer.send_ack(Peer())
        async with rig.connect() as refusal:
            assert isinstance(refusal, Denial) and refusal.status == 429
            assert peer.opened
    assert rig.access.inspect_usage().device_slots.free == 1 and not rig.ends


async def test_binary_hello_is_not_text() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM.encode()) is None
        assert rig.names == 0
    rig.rejected("invalid_control", 1002)


async def test_window_from_101_commit() -> None:
    rig = Rig()
    async with rig.connect() as peer:
        assert isinstance(peer, Handshake)
        await rig.clock.advance(5_000)
        assert not rig.clock.pending and rig.upgrade(peer) is None
        await rig.clock.advance(4_997_000)
        assert peer.receive(SIM) and not rig.ends


async def test_duplicate_upgrade_cannot_extend_window() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        await rig.clock.advance(1_000)
        with pytest.raises(RuntimeError):
            rig.upgrade(peer)
        assert rig.accepted == [0]
        await rig.clock.advance(4_999_000)
        rig.rejected("invalid_control", 1002)


async def test_window_from_send_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig()
    original = Selection.wire

    def slow_wire(selection: Selection) -> str:
        rig.clock.now += 5_000
        return original(selection)

    monkeypatch.setattr(Selection, "wire", slow_wire)
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        socket = Peer()
        socket.ready.clear()
        await rig.clock.advance(1_000)
        sending = asyncio.create_task(peer.send_ack(socket))
        await rig.clock.advance(247_000)
        assert socket.busy and not rig.ends
        socket.ready.set()
        assert await sending and peer.opened


@pytest.mark.parametrize("expire", [False, True])
async def test_session_writer_waits_for_drain(expire: bool) -> None:
    rig = Rig()
    rig.transport = socket = Peer()
    socket.drained.clear()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        with pytest.raises(RuntimeError):
            _ = peer.session
        sending = asyncio.create_task(peer.send_ack(socket))
        await settle()
        assert peer.opened and socket.busy
        session = peer.session
        assert session is peer.session
        async with session.open():
            common = dict(v=1, sid=peer.opened.sid, turn=1)
            greeting = json.dumps(dict(common, type="wake_event", source="button", greeting=True))
            socket.incoming.put_nowait(greeting)
            assert await session.receive() == greeting
            reply = json.dumps(dict(common, type="reply_begin", kind="greeting"))

            async def answer(turn: Fence) -> str:
                assert session.send(turn, reply)
                await asyncio.Event().wait()
                raise AssertionError

            session.start(1, answer, "cancel")
            await rig.clock.advance(249_999)
            assert session.output_depth == 1 and len(socket.sent) == 1
            assert not socket.closed
            if expire:
                await rig.clock.advance(1)
                assert not await sending and socket.closed == [1013]
                assert len(socket.sent) == 1
            else:
                socket.drained.set()
                assert await sending
                await settle()
                assert socket.sent[1:] == [reply] and not socket.closed


async def test_uncommitted_ack_cannot_hand_off() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        socket = Peer()
        socket.ready.clear()
        sending = asyncio.create_task(peer.send_ack(socket))
        await settle()
        assert not await peer.send_ack(Peer())
        assert peer.receive(b"media") is None
        socket.ready.set()
        assert not await sending and not socket.sent
        rig.rejected("invalid_control", 1002)


async def test_stale_before_101() -> None:
    rig = Rig()
    async with rig.connect() as peer:
        assert isinstance(peer, Handshake)
        assert peer.receive(SIM) is None and rig.names == 0
        rig.directory.revoke("sim")
        denied = rig.upgrade(peer)
        assert denied and denied.status == 401 and not peer.check()
        assert not rig.ends and rig.clock.pending == len(rig.accepted) == 0


async def test_missing_commit_and_late_callback() -> None:
    class LostCommit(Peer):
        late: Callable[[], None]

        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            assert allowed()
            self.late = committed

    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        socket = LostCommit()
        assert not await peer.send_ack(socket)
        socket.late()
        assert peer.opened is None and socket.closed == [1011]
        assert not await peer.send_ack(socket)


async def test_write_setup_outside_window() -> None:
    rig = Rig()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        socket = Peer()
        socket.ready.clear()
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()

        def setup(
            loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, Any]
        ) -> asyncio.Task[Any]:
            rig.clock.now += 5_000
            return asyncio.Task(coro, loop=loop)

        try:
            loop.set_task_factory(setup)
            sending = asyncio.create_task(peer.send_ack(socket))
            await settle()
        finally:
            loop.set_task_factory(original)
        await rig.clock.advance(249_999)
        socket.ready.set()
        assert await sending and not rig.ends
