"""SV-019 interface 3. Transport events own quota, session and write boundaries."""

import asyncio
import json
from collections.abc import Callable

import pytest

from mikrobi.adapters.v1.hello.admission import Handshake
from mikrobi.identity.admission import Denial
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.sessions.core.ports import Fence, Frame
from mikrobi.sessions.core.session import Session
from tests.harness.clock import settle
from tests.sv_006.test_session import Peer, waiting
from tests.sv_019.test_admission import SIM, Rig

pytestmark = pytest.mark.asyncio


async def test_expiry_at_101_returns_quota() -> None:
    rig = Rig(slots=1, units=1)
    rig.utc = 199
    async with rig.connect() as pending:
        assert isinstance(pending, Handshake)
        rig.utc = 200
        assert not pending.upgraded()
        assert not pending.upgraded() and pending.receive(SIM) is None
        assert rig.names == rig.clock.pending == len(rig.ends) == 0
        assert rig.access.inspect_usage().device_slots.free == 1
        assert rig.directory.inspect_device_usage("sim").free == 1
        assert rig.directory.inspect_household_usage("sim").free == 1
        rig.utc = 199
        async with rig.connect() as retry:
            assert isinstance(retry, Denial) and retry.status == 401


@pytest.mark.parametrize("now", [149, 150])
async def test_101_checks_presented_generation(now: int) -> None:
    rig = Rig(slots=1, units=1)
    async with rig.connect() as pending:
        assert isinstance(pending, Handshake)
        rig.directory.rotate("sim", Credential(Digest.of("fixture-next"), 2, 100, 300), 150)
        rig.utc = now
        if now == 149:
            assert pending.upgraded()
            rig.utc = 150
            assert pending.receive(SIM)
        else:
            async with rig.connect() as fresh:
                assert isinstance(fresh, Denial) and fresh.status == 401
            assert not pending.upgraded()
            async with rig.connected(claim="next") as replacement:
                assert replacement.receive(SIM)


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


async def test_replacement_fences_before_transport_close() -> None:
    rig = Rig(slots=1)
    rig.transport = socket = Peer()
    dispatch: list[tuple[int, int, bool]] = []
    async with rig.connected() as old:
        assert old.receive(SIM) and await old.send_ack(socket)
        socket.ready.clear()
        session = old.session
        async with session.open():
            turn = await queue_greeting(session, "s1")

            def cancel(deadline: int) -> None:
                dispatch.append((deadline, session.output_depth, bool(socket.closed)))

            assert session.on_cancel(turn, "asr", cancel)
            await rig.clock.advance(5000)
            async with rig.connected() as replacement:
                assert not old.check()
                assert dispatch == [(1_005_000, 0, False)]
                assert session.local_deadline_us == 105_000
                assert socket.closed == [1008]
                rig.rejected("policy", 1008, "s1")
                assert replacement.receive(SIM) and await replacement.send_ack(Peer())
                assert not session.send(turn, "late") and not old.check()
                await rig.clock.advance(120_000)
                assert len(socket.sent) == len(dispatch) == len(socket.closed) == 1


async def test_ack_timeout_fences_during_handoff() -> None:
    rig = Rig()
    rig.transport = socket = Peer()
    socket.drained.clear()
    dispatch: list[tuple[int, bool]] = []
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        sending = asyncio.create_task(peer.send_ack(socket))
        await settle()
        session = peer.session
        async with session.open():
            turn = await queue_greeting(session, "s1")

            def cancel(deadline: int) -> None:
                dispatch.append((deadline, bool(socket.closed)))

            assert session.on_cancel(turn, "asr", cancel)
            await rig.clock.advance(250_000)
            assert dispatch == [(1_250_000, False)] and session.output_depth == 0
            assert socket.closed == [1013] and len(socket.sent) == 1
            assert not await sending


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
