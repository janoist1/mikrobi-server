"""SV-019 interface 3. Transport events own quota, session and write boundaries."""

import asyncio
import json
from collections.abc import Callable

import pytest

from mikrobi.adapters.v1.hello.admission import Handshake
from mikrobi.sessions.core.ports import Fence, Frame
from mikrobi.sessions.core.session import Session
from tests.harness.clock import settle
from tests.sv_006.test_session import Peer, waiting
from tests.sv_019.test_admission import SIM, Rig

pytestmark = pytest.mark.asyncio


async def test_eof_before_101_returns_last_unit() -> None:
    rig = Rig(slots=1, units=1)
    with pytest.raises(EOFError):
        async with rig.connect() as attempt:
            assert isinstance(attempt, Handshake)
            late_commit = attempt.upgraded
            await rig.clock.advance(5000)
            raise EOFError
    async with rig.connect() as retry:
        assert isinstance(retry, Handshake)
        assert not late_commit()
        assert retry.upgraded() and retry.receive(SIM)
        assert await retry.send_ack(Peer())
    assert rig.directory.inspect_device_usage("sim").used == 1


async def test_quota_settles_only_at_101() -> None:
    rig = Rig()
    async with rig.connect() as peer:
        assert isinstance(peer, Handshake)
        for inspect in (rig.directory.inspect_device_usage, rig.directory.inspect_household_usage):
            usage = inspect("sim")
            assert (usage.used, usage.reserved) == (0, 1)
        assert rig.access.reserve_usage(peer.admission, 1) is None
        assert peer.upgraded() and not peer.upgraded()
        for inspect in (rig.directory.inspect_device_usage, rig.directory.inspect_household_usage):
            usage = inspect("sim")
            assert (usage.used, usage.reserved) == (1, 0)


async def test_irreversible_ack_at_expiry_keeps_sid() -> None:
    rig = Rig()
    closed_at_commit: list[int] = []

    class Boundary(Peer):
        async def send(
            self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
        ) -> None:
            rig.clock.now += 249_999
            assert allowed()
            self.sent.append(frame)
            rig.clock.now += 1
            committed()
            closed_at_commit.extend(self.closed)

    rig.transport = socket = Boundary()
    async with rig.connected() as peer:
        ack = peer.receive(SIM)
        assert ack and not await peer.send_ack(socket)
        assert closed_at_commit == [1013]
        assert socket.sent == [ack] and peer.opened is None
        rig.rejected("overload", 1013, json.loads(ack)["sid"])


async def test_pre_upgrade_replacement_preserves_new_reservation() -> None:
    rig = Rig(slots=1, units=2)
    async with rig.connect() as first, rig.connect() as second:
        assert isinstance(first, Handshake) and isinstance(second, Handshake)
        assert not first.check() and not first.upgraded()
        assert second.upgraded() and second.receive(SIM)
        assert not rig.ends
    usage = rig.directory.inspect_device_usage("sim")
    assert (usage.used, usage.reserved) == (1, 0)


async def test_session_after_drain_writes_immediately() -> None:
    rig = Rig()
    socket = Peer()
    async with rig.connected() as peer:
        assert peer.receive(SIM) and await peer.send_ack(socket)
        session = peer.session
        async with session.open():
            assert session.send(session.socket_fence, "control")
            await settle()
            assert socket.sent[1:] == ["control"]


async def queue_greeting(session: Session, sid: str) -> Fence:
    reply = json.dumps(dict(type="reply_begin", v=1, sid=sid, turn=1, kind="greeting"))

    async def greet(fence: Fence) -> str:
        assert session.send(fence, reply)
        return await waiting(fence)

    token = session.start(1, greet, "cancel")
    await settle()
    assert session.output_depth == 1
    return token


@pytest.mark.parametrize("expire", [False, True])
async def test_first_write_gets_full_window(expire: bool) -> None:
    rig = Rig()
    rig.transport = socket = Peer()
    socket.drained.clear()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        sending = asyncio.create_task(peer.send_ack(socket))
        await rig.clock.advance(5000)
        profile = peer.opened
        assert profile and socket.busy
        session = peer.session
        assert session is peer.session
        async with session.open():
            await queue_greeting(session, profile.sid)
            await rig.clock.advance(235_000)
            socket.ready.clear()
            socket.drained.set()
            assert await sending
            await settle()
            assert socket.busy and len(socket.sent) == 1
            await rig.clock.advance(15_000)
            assert not socket.closed
            await rig.clock.advance(234_999)
            assert not socket.closed
            if expire:
                await rig.clock.advance(1)
                assert socket.closed == [1011] and len(socket.sent) == 1
            else:
                socket.ready.set()
                await settle()
                assert len(socket.sent) == 2 and not socket.closed


async def test_cancel_cutoff_does_not_wait_for_handoff() -> None:
    rig = Rig()
    rig.transport = socket = Peer()
    socket.drained.clear()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        sending = asyncio.create_task(peer.send_ack(socket))
        await rig.clock.advance(5000)
        profile = peer.opened
        assert profile
        session = peer.session
        assert session is peer.session
        async with session.open():
            turn = session.start(1, waiting, "cancel")
            await settle()
            assert session.cancel(turn, "cancel")
            await rig.clock.advance(79_999)
            assert not socket.closed and not session.live(turn)
            await rig.clock.advance(1)
            assert socket.closed == [1011] and len(socket.sent) == 1
            assert not await sending


async def test_cancel_purges_queued_greeting_before_drain() -> None:
    rig = Rig()
    rig.transport = socket = Peer()
    socket.drained.clear()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        sending = asyncio.create_task(peer.send_ack(socket))
        await settle()
        session = peer.session
        async with session.open():
            turn = await queue_greeting(session, "s1")
            assert session.cancel(turn, "cancel")
            await rig.clock.advance(79_999)
            assert not socket.closed and len(socket.sent) == 1
            socket.drained.set()
            assert await sending
            await settle()
            assert socket.sent[1:] == ["cancel"]
