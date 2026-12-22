"""SV-019 interface 4. Transport events own quota, session and write boundaries."""

import asyncio
import json
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from mikrobi.adapters.v1.hello.admission import Handshake
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Device
from mikrobi.identity.principals import Board
from mikrobi.identity.quotas import Quota
from mikrobi.sessions.core.ports import Fence, Frame
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.core.writer import CUTOFF_US
from tests.harness.clock import settle
from tests.sv_006.test_session import Peer, waiting
from tests.sv_019.test_admission import SIM, Rig

pytestmark = pytest.mark.asyncio


def usage(rig: Rig) -> list[tuple[int, int]]:
    """Used and reserved units of the device and of the household."""
    sources = rig.directory.inspect_device_usage, rig.directory.inspect_household_usage
    return [(account("sim").used, account("sim").reserved) for account in sources]


@pytest.mark.parametrize("status", [401, 409, 429, 503])
async def test_denial_at_101_is_typed_and_touches_nobody(status: int) -> None:
    """The same change right before the request and right before the 101 gives the same answer."""
    rig = Rig(slots=1, units=2)
    rig.directory.rotate("sim", Credential(Digest.of("fixture-next"), 2, 100, 300), 150)
    async with rig.connect() as pending, rig.connected(board=Board.T25S, claim="t25s") as live:
        assert usage(rig) == [(0, 0)] * 2
        if status == 401:
            rig.utc = 150
        elif status == 409:
            rig.directory.put_device(Device("other", "sim", "sim", Board.SIM, Quota(10)))
        elif status == 429:
            rig.directory.put_device(Device("sim", "sim", "sim", Board.SIM, Quota(0)))
        denied = rig.upgrade(pending)
        assert denied and denied.status == status
        assert (denied.retry_after_s is None) == (status in {401, 409})
        assert isinstance(pending, Handshake) and not pending.check()
        with pytest.raises(RuntimeError):
            rig.upgrade(pending)
        assert pending.receive(SIM) is None and usage(rig) == [(0, 0)] * 2
        if status != 503:
            async with rig.connect() as fresh:
                assert fresh == denied
        assert live.check() and rig.accepted == [0] and not rig.ends


async def test_only_a_written_101_replaces_the_live_session() -> None:
    rig = Rig(slots=1)
    rig.directory.rotate("sim", Credential(Digest.of("fixture-next"), 2, 100, 300), 150)
    rig.transport = socket = Peer()
    async with rig.connected(claim="next") as live:
        assert live.receive(SIM) and await live.send_ack(socket)
        session = live.session
        async with session.open():
            turn = session.start(1, waiting, "cancel")
            with pytest.raises(EOFError):
                async with rig.connect(claim="next"):
                    assert live.check() and session.live(turn)
                    raise EOFError
            async with rig.connect() as pending:
                rig.utc = 150
                denied = rig.upgrade(pending)
                assert denied and denied.status == 401
            assert live.check() and session.live(turn) and not socket.closed
            async with rig.connected(claim="next"):
                assert not live.check() and not session.live(turn)
                assert socket.closed == [1008]


@pytest.mark.parametrize("now", [149, 150])
async def test_101_checks_presented_generation(now: int) -> None:
    rig = Rig(slots=1, units=1)
    async with rig.connect() as pending:
        assert isinstance(pending, Handshake)
        rig.directory.rotate("sim", Credential(Digest.of("fixture-next"), 2, 100, 300), 150)
        rig.utc = now
        if now == 149:
            assert rig.upgrade(pending) is None
            rig.utc = 150
            assert pending.receive(SIM)
        else:
            denied = rig.upgrade(pending)
            assert denied and denied.status == 401
            async with rig.connected(claim="next") as replacement:
                assert replacement.receive(SIM)


async def test_eof_before_101_holds_nothing() -> None:
    rig = Rig(slots=1, units=1)
    with pytest.raises(EOFError):
        async with rig.connect() as attempt:
            assert isinstance(attempt, Handshake)
            await rig.clock.advance(5000)
            assert usage(rig) == [(0, 0)] * 2
            raise EOFError
    with pytest.raises(RuntimeError):
        rig.upgrade(attempt)
    assert not rig.accepted
    async with rig.connected() as retry:
        assert retry.receive(SIM) and await retry.send_ack(Peer())
    assert usage(rig) == [(1, 0)] * 2


async def test_failed_101_charges_nothing() -> None:
    rig = Rig(slots=1, units=1)

    def lost() -> None:
        assert usage(rig) == [(0, 1)] * 2
        raise ConnectionError

    with pytest.raises(ConnectionError):
        async with rig.connect() as attempt:
            assert isinstance(attempt, Handshake)
            attempt.upgrade(lost)
    assert usage(rig) == [(0, 0)] * 2 and rig.clock.pending == 0
    assert rig.access.inspect_usage().device_slots.free == 1


async def test_hello_window_starts_after_101_write() -> None:
    rig = Rig()
    loop = asyncio.get_running_loop()
    original = loop.get_task_factory()

    def slow(loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        rig.clock.now += 5_000
        return asyncio.Task(coro, loop=loop)

    def write() -> None:
        rig.clock.now += 5_000
        rig.accepted.append(rig.clock.now)

    async with rig.connect() as peer:
        assert isinstance(peer, Handshake)
        try:
            loop.set_task_factory(slow)
            assert peer.upgrade(write) is None
        finally:
            loop.set_task_factory(original)
        await rig.clock.advance(rig.accepted[0] + 4_999_999 - rig.clock.now)
        assert peer.check() and not rig.ends
        await rig.clock.advance(1)
        rig.rejected("invalid_control", 1002)


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("stubborn", [False, True])
async def test_exit_ends_the_ack_write(committed: bool, stubborn: bool) -> None:
    """The caller waits in an enclosing group, so only the context itself can end the write."""

    class Stubborn(Peer):
        def abort(self, code: int) -> None:
            self.closed.append(code)

    rig = Rig()
    socket = Stubborn() if stubborn else Peer()
    (socket.drained if committed else socket.ready).clear()
    busy_at_exit: list[bool] = []

    async def lose(owner: asyncio.TaskGroup) -> None:
        with pytest.raises(EOFError):
            async with rig.connected() as peer:
                assert peer.receive(SIM)
                sending.append(owner.create_task(peer.send_ack(socket)))
                await settle()
                assert socket.busy and (peer.opened is not None) == committed
                raise EOFError
        busy_at_exit.append(socket.busy)

    sending: list[asyncio.Task[bool]] = []
    async with asyncio.TaskGroup() as owner:
        losing = owner.create_task(lose(owner))
        await settle()
        # Read the outcome first, so that a write that is still stuck fails instead of hanging.
        left = losing.done()
        closed, ended = list(socket.closed), [task.done() for task in sending]
        socket.ready.set()
        socket.drained.set()
    assert left and closed == [1011] and ended == [True] and busy_at_exit == [False]
    assert not sending[0].result()
    assert len(socket.sent) == committed and rig.clock.pending == 0 and not rig.ends


async def test_cancelled_ack_caller_closes_the_connection() -> None:
    rig = Rig()
    socket = Peer()
    socket.ready.clear()
    async with rig.connected() as peer:
        assert peer.receive(SIM)
        sending = asyncio.create_task(peer.send_ack(socket))
        await settle()
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
        await settle()
        assert socket.closed == [1011] and not socket.busy and not socket.sent
        assert not peer.check() and rig.clock.pending == 0
        assert rig.access.inspect_usage().device_slots.reserved == 0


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


async def test_crossed_upgrades_share_the_last_unit() -> None:
    rig = Rig(slots=1, units=1)
    async with rig.connect() as first, rig.connect() as second:
        assert isinstance(first, Handshake) and isinstance(second, Handshake)
        assert rig.upgrade(second) is None
        denied = rig.upgrade(first)
        assert denied and denied.status == 429
        assert second.receive(SIM) and not rig.ends
    assert usage(rig) == [(1, 0)] * 2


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
            await rig.clock.advance(CUTOFF_US - 1)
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
            await rig.clock.advance(CUTOFF_US - 1)
            assert not socket.closed and len(socket.sent) == 1
            socket.drained.set()
            assert await sending
            await settle()
            assert socket.sent[1:] == ["cancel"]
