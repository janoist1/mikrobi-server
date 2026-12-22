"""Old ownership ends before the new one starts, and nothing crosses a scope or a socket."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace

import pytest

from mikrobi.adapters.v1.hello.negotiation import Resume
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal, Scope, SimPrincipal
from mikrobi.sessions.resume.ownership import Owners
from mikrobi.sessions.resume.records import MAX_BYTES, WINDOW_US, Exchange
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import PACKET, Peer, waiting
from tests.sv_022.rig import Rig, hello, text, turns

pytestmark = pytest.mark.asyncio


async def test_replacement_fences_before_the_claim_returns() -> None:
    rig = Rig()
    async with rig.session() as old:
        assert await old.turn(1)
        late: list[str] = []
        fence = old.session.start(2, waiting, "cancel")
        assert old.session.on_cancel(fence, "asr", old.dispatched.append)
        assert old.owner.remember(2, text(2))
        stream = old.session.stream(fence, 2)
        await settle()
        old.transport.ready.clear()
        assert old.session.send(stream, PACKET) and old.session.send(fence, "caption")
        await settle()
        assert old.transport.busy
        before = list(old.transport.sent)
        async with rig.link(own=False) as new:
            assert old.owner.open  # A prepared attempt touches nobody.
            # From here to the assertions nothing awaits, so no task can hide a late end.
            new.upgrade()
            assert not old.owner.open and not old.transport.closed
            owner = new.claim(rig)
            assert owner is not None
            assert old.transport.closed == [1008] and old.dispatched == [1_000_000]
            assert not old.peer.check() and not old.session.check()
            assert not old.session.live(fence) and not old.session.live(stream)
            assert old.session.output_depth == 0
            assert not old.session.post(fence, lambda: late.append("effect"))
            assert not old.owner.confirm() and not old.owner.remember(2, text(9))
            assert old.owner.health(1, {}) is None and old.owner.timing(1, 1, {}) is None
            assert old.owner.context == ()
            with pytest.raises(ConnectionError):
                await old.guard.send("late", lambda: True, lambda: late.append("taken"))
            with pytest.raises(EOFError):
                await old.guard.receive()
            old.transport.ready.set()
            await rig.clock.advance(100_000)
            assert old.transport.sent == before and not late
            assert old.session.trace.markers["server_abort_local_work_stopped"] == 1
            with owner:
                new.owner, new.guard = owner, owner.guard(new.transport)
                assert await new.greet(hello("s1", 1)) == "context"
                assert turns(new.owner.context) == [1] and new.sid == "s2"
                # RES-4: only the new acknowledgement, and the IDs start again.
                assert len(new.transport.sent) == 1
                await new.turn(1)
                assert new.session.stream(new.session.start(2, waiting, "cancel"), 2)


@pytest.mark.parametrize("end", ["turn_end", "cancel", "cancelled"])
@pytest.mark.parametrize("written", [False, True])
async def test_only_a_written_end_is_acknowledged(end: str, written: bool) -> None:
    rig = Rig()
    async with rig.session() as old:
        if not written:
            old.transport.ready.clear()
        await old.turn(1, end)
        async with rig.link() as new:
            old.transport.ready.set()
            await settle()
            assert len(old.transport.sent) == 1 + written
            assert await new.greet(hello("s1", 1)) == ("context" if written else "expired")
            assert turns(new.owner.context) == ([1] if written else [])


async def test_what_looks_like_an_end_is_none() -> None:
    rig = Rig()
    async with rig.session() as old:
        fence = old.session.start(1, waiting, "cancel")
        assert old.owner.remember(1, text(1))
        for frame in (
            json.dumps({"type": "transcript", "sid": "s1", "turn": 1, "text": '{"type":"cancel"}'}),
            json.dumps({"type": "turn_end", "sid": "s2", "turn": 1}),
            json.dumps({"type": "cancel", "sid": "s1", "turn": True}),
            json.dumps(["turn_end", 1]),
            "no json",
        ):
            assert old.session.send(fence, frame)
        assert old.session.send(old.session.stream(fence, 2), PACKET)
        await settle()
        assert len(old.transport.sent) == 7
        async with rig.link() as new:
            assert await new.greet(hello("s1", 1)) == "expired"


async def test_input_that_arrives_with_the_replacement_is_discarded() -> None:
    rig = Rig()
    async with rig.session() as old:
        old.transport.incoming.put_nowait("first")
        assert await old.session.receive() == "first"
        reader = asyncio.create_task(old.guard.receive())
        await asyncio.sleep(0)
        old.transport.incoming.put_nowait("late")
        async with rig.link():
            with pytest.raises(EOFError):
                await reader


@pytest.mark.parametrize("opened", [False, True])
async def test_a_lost_transport_ends_everything_at_once(opened: bool) -> None:
    rig = Rig()
    async with rig.link() as link:
        fence = None
        if opened:
            assert await link.greet(hello())
            fence = link.session.start(1, waiting, "cancel")
        link.transport.incoming.put_nowait(None)
        with pytest.raises(EOFError):
            await link.guard.receive()
        # The caller has not reacted yet.
        assert link.owner.ended and link.transport.closed == [1000]
        assert fence is None or not link.session.live(fence)
        assert rig.owners.stored == opened


async def test_a_socket_gets_one_acknowledgement() -> None:
    rig = Rig()
    async with rig.session() as link:
        again = json.dumps(link.ack | {"sid": "s9"})
        with pytest.raises(ConnectionError):
            await link.guard.send(again, lambda: True, lambda: None)
        assert len(link.transport.sent) == 1


async def test_only_acknowledged_text_is_stored() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        old.session.start(2, waiting, "cancel")
        assert old.owner.remember(2, text(2))
    # No offer can reach turn 2, so only a look inside shows that its text is gone.
    (record,) = rig.owners._records._by_sid.values()
    assert record.turns == ((1, text(1)),) and record.settled == 1


@pytest.mark.parametrize("last", [1, 2])
async def test_forgotten_text_is_gone_whether_its_turn_settles_or_not(last: int) -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        old.session.start(2, waiting, "cancel")
        assert old.owner.forget(last) and not old.owner.forget(last - 1)
        assert not old.owner.remember(last - 1, text(1))
    assert not old.owner.forget(3), "the end was first"
    (record,) = rig.owners._records._by_sid.values()
    assert record.settled == 1 and record.restore(1) == ()


async def test_a_confirmation_spends_only_its_own_scope() -> None:
    rig = Rig()
    for principal in ("robot-a", "robot-b"):
        async with rig.session(principal=principal) as old:
            await old.turn(1)
    async with rig.session(hello("s1", 1)) as mine:
        assert mine.owner.confirm() and rig.owners.stored == 1
    async with rig.session(hello("s2", 1), "robot-b") as other:
        assert turns(other.owner.context) == [1]


async def test_lookup_refuses_another_scope_of_the_owner() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
    async with rig.link() as new:
        offer = Resume("s1", 1, ())
        for change in ({"epoch": 9}, {"device": "device-b"}, {"household": "home-b"}):
            assert not rig.owners.lookup(replace(new.owner.scope, **change), offer)
        assert new.owner.context == () and rig.owners.lookup(new.owner.scope, offer)


async def test_a_session_that_notices_its_revocation_leaves_no_record() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        rig.directory.revoke("robot-a")
        assert not old.peer.check() and old.owner.ended
        assert rig.owners.stored == 0


async def test_a_transport_wrapped_after_the_replacement_is_aborted() -> None:
    rig = Rig()
    async with rig.link(own=False) as old:
        # This listener waits between its claim and guard(), and the newer one arrives there.
        old.upgrade()
        owner = old.claim(rig)
        assert owner is not None
        async with rig.link() as new:
            with owner:
                guard = owner.guard(old.transport)
                assert old.transport.closed == [1008]
                with pytest.raises(EOFError):
                    await guard.receive()
                with pytest.raises(ConnectionError):
                    await guard.send("late", lambda: True, lambda: None)
            assert await new.greet(hello()) == "fresh"
        assert old.transport.closed == [1008]


async def test_an_outdated_claim_leaves_the_newer_owner_alone() -> None:
    rig = Rig()
    async with rig.link(own=False) as slow:
        slow.upgrade()
        async with rig.session() as new:
            assert slow.claim(rig) is None and slow.transport.closed == [1008]
            assert rig.owners.claim(new.peer) is None  # Duplicate of the live one.
            assert new.owner.open and not new.transport.closed
            await new.turn(1)


async def test_the_later_101_wins_over_the_earlier_request() -> None:
    rig = Rig()
    async with rig.link(own=False) as early, rig.session() as old:
        early.own(rig)
        assert old.transport.closed == [1008] and old.owner.ended
        assert await early.greet(hello()) == "fresh" and early.owner.open


async def test_lookup_needs_a_claim_and_ends_with_the_acknowledgement() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        async with rig.link(own=False) as new:
            new.upgrade()
            ack = new.peer.receive(hello("s1", 1))
            assert ack and json.loads(ack)["resume_state"] == "expired"
        async with rig.session() as other:
            await other.turn(1)
            assert not rig.owners.lookup(other.owner.scope, Resume("s1", 1, ()))
            assert other.owner.context == ()


class Stub:
    """A connection of one fixed scope whose admission stays current, unlike a real one."""

    def __init__(self, current: set[Admission]) -> None:
        self.admission = Admission(SimPrincipal(Scope("p", "d", "h", 1), frozenset()))
        self.alive = True
        self.hook: Callable[[], None] | None = None
        current.add(self.admission)

    def check(self) -> bool:
        hook, self.hook = self.hook, None
        if hook is not None:
            hook()
        return self.alive


async def test_an_older_session_that_does_not_end_blocks_the_scope() -> None:
    current = set[Admission]()
    owners = Owners(Clock(), current.__contains__, lambda _scope: True)
    first = Stub(current)
    assert owners.claim(first)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="did not end"):
            owners.claim(Stub(current))
    first.alive = False
    assert owners.claim(Stub(current))


class Broken(Peer):
    def abort(self, code: int) -> None:
        super().abort(code)
        raise OSError


async def test_a_failing_transport_cannot_keep_the_old_session_alive() -> None:
    rig = Rig()
    async with rig.link(transport=Broken()) as old:
        assert await old.greet(hello())
        fence = old.session.start(1, waiting, "cancel")
        with pytest.raises(OSError):
            async with rig.link():
                pass
        assert old.owner.ended and not old.session.live(fence)
        async with rig.session() as new:
            await new.turn(1)


@pytest.mark.parametrize("action", ["revoke", "release"])
async def test_a_hook_that_ends_the_new_admission_wins(action: str) -> None:
    rig = Rig()
    async with rig.session() as old:

        def hook(_deadline: int) -> None:
            if action == "revoke":
                rig.directory.revoke("robot-a")
            else:
                rig.access.release(new.peer.admission)

        # The hook runs inside the claim, while the older turn is being fenced.
        turn = old.session.start(1, waiting, "cancel")
        assert old.session.on_cancel(turn, "asr", hook)
        async with rig.link(own=False) as new:
            new.upgrade()
            assert new.claim(rig) is None and new.transport.closed == [1008]
            assert old.transport.closed == [1008]
            assert rig.owners.stored == 1
        rig.owners.check()
        assert rig.owners.stored == (action == "release")


async def test_a_nested_claim_is_not_overwritten() -> None:
    current = set[Admission]()
    owners = Owners(Clock(), current.__contains__, lambda _scope: True)
    first, second, third = (Stub(current) for _ in range(3))
    assert owners.claim(first)

    def nested() -> None:
        first.alive = False
        assert owners.claim(third)

    first.hook = nested
    assert owners.claim(second) is None
    assert owners.claim(third) is None  # Still registered, so this is a duplicate.


async def test_revocation_ends_the_socket_and_all_records() -> None:
    rig = Rig()
    async with rig.session() as first:
        await first.turn(1)
    async with rig.session() as old, rig.session(principal="robot-b") as other:
        fence = old.session.start(1, waiting, "cancel")
        assert rig.owners.stored == 1
        rig.directory.revoke("robot-a")
        rig.owners.check()
        assert old.transport.closed == [1008] and not old.session.live(fence)
        assert json.loads(old.errors[0])["code"] == "policy"
        assert rig.owners.stored == 0
        assert other.owner.open and not other.transport.closed
        await other.turn(1)
    assert rig.owners.stored == 1


async def test_one_failing_end_does_not_spare_the_others() -> None:
    rig = Rig()
    async with rig.link(transport=Broken()), rig.session(principal="robot-b") as other:
        rig.directory.revoke("robot-a")
        rig.directory.revoke("robot-b")
        with pytest.raises(OSError):
            rig.owners.check()
        assert other.transport.closed == [1008]


@pytest.mark.parametrize("noticed", [False, True])
async def test_records_do_not_return_with_an_old_binding(noticed: bool) -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
    rig.assign("device-a", "robot-a", "home-b")
    if noticed:
        rig.owners.check()
        assert rig.owners.stored == 0
    rig.assign("device-a", "robot-a", "home-a")
    async with rig.link() as new:
        assert rig.owners.stored == 0
        assert await new.greet(hello("s1", 1)) == "expired"


async def test_a_foreign_offer_looks_like_an_unknown_one_and_spends_nothing() -> None:
    rig = Rig()
    async with rig.session() as mine:
        await mine.turn(1)
    acks = []
    for sid in ("s1", "never"):
        async with rig.link("robot-b") as thief:
            assert await thief.greet(hello(sid, 1)) == "expired"
            assert thief.owner.confirm() and thief.owner.context == ()
            acks.append(thief.ack | {"sid": ""})
    assert acks[0] == acks[1]
    async with rig.link() as back:
        assert await back.greet(hello("s1", 1)) == "context"


@pytest.mark.parametrize(
    ("turn", "state"), [(0, "context"), (2, "context"), (3, "expired"), (2**32 - 1, "expired")]
)
async def test_forged_and_future_turns(turn: int, state: str) -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        await old.turn(2, "cancelled")
        old.session.start(3, waiting, "cancel")
        assert old.owner.remember(3, text(3))
    async with rig.link() as new:
        assert await new.greet(hello("s1", turn)) == state
        assert turns(new.owner.context) == ([1, 2][:turn] if state == "context" else [])


@pytest.mark.parametrize(
    ("age", "state"),
    [(WINDOW_US, "context"), (WINDOW_US + 1, "expired"), (WINDOW_US - 1, "context")],
)
async def test_window_equality(age: int, state: str) -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        # The end counts, not the join of slow work behind it.
        old.session.start(2, waiting, "cancel")
        await settle()
        old.transport.incoming.put_nowait(None)
        with pytest.raises(EOFError):
            await old.session.receive()
        await rig.clock.advance(5_000)
    await rig.clock.advance(age - 5_000)
    async with rig.link() as new:
        assert await new.greet(hello("s1", 1)) == state


async def test_process_restart_restores_nothing() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
    rig.restart()
    async with rig.link() as new:
        assert await new.greet(hello("s1", 1)) == "expired"
        assert new.sid != "s1" and rig.owners.stored == 0


async def test_an_unwritten_acknowledgement_leaves_no_session() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
    async with rig.link() as lost:
        lost.transport.ready.clear()
        ack = lost.peer.receive(hello("s1", 1))
        sending = asyncio.create_task(lost.peer.send_ack(lost.guard))
        await settle()
        assert ack and not lost.owner.open and lost.owner.context == ()
        assert not lost.owner.confirm()
        with pytest.raises(RuntimeError):
            lost.owner.bind(None)  # type: ignore[arg-type]
        async with rig.link() as new:
            assert lost.transport.closed == [1008]
            assert not await sending and not lost.transport.sent
            assert rig.owners.stored == 1
            assert await new.greet(hello("s1", 1)) == "context"


async def test_a_used_session_name_is_never_acknowledged_again() -> None:
    rig = Rig()
    async with rig.session():
        pass
    rig.sids = (sid for sid in ("s1", "live", "live"))
    async with rig.link() as recorded:
        assert await recorded.greet(hello()) is None and not recorded.transport.sent
    async with rig.session() as live, rig.link("robot-b") as twin:
        assert await twin.greet(hello()) is None and not twin.transport.sent
        assert live.owner.open


async def test_first_valid_message_spends_the_records_once() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
    async with rig.session(hello("s1", 1)) as lost:
        assert turns(lost.owner.context) == [1]
    assert rig.owners.stored == 2  # The offered one and the unconfirmed one.
    async with rig.session(hello("s1", 1)) as new:
        assert new.owner.confirm() and not new.owner.confirm()
        assert rig.owners.stored == 0
        await new.turn(1)
    async with rig.session(hello("s3", 1)) as last:
        assert turns(last.owner.context) == [1, 1]


async def test_a_message_needs_the_bound_session() -> None:
    rig = Rig()
    async with rig.link() as link:
        assert link.peer.receive(hello()) and await link.peer.send_ack(link.guard)
        with pytest.raises(RuntimeError, match="bind"):
            link.owner.confirm()
        link.owner.bind(link.peer.session)
        with pytest.raises(RuntimeError):
            link.owner.bind(link.peer.session)
        with pytest.raises(RuntimeError):
            link.owner.guard(link.transport)
        assert link.owner.confirm()


async def test_a_demo_owns_no_scope() -> None:
    rig = Rig()
    demo = type("Demo", (), {"admission": Admission(DemoPrincipal())})()
    with pytest.raises(ValueError):
        rig.owners.claim(demo)


async def test_unused_text_is_erased_after_the_window() -> None:
    rig = Rig()
    task = asyncio.create_task(rig.owners.expire())
    async with rig.session() as old:
        await old.turn(1)
    await rig.clock.advance(1_000_000)
    async with rig.session(principal="robot-b"):
        pass
    await rig.clock.advance(WINDOW_US - 1_000_000)
    assert rig.owners.stored == 2
    await rig.clock.advance(1)
    assert rig.owners.stored == 1
    await rig.clock.advance(1_000_000)
    assert rig.owners.stored == 0 and rig.clock.pending == 0
    async with rig.session():
        pass
    await rig.clock.advance(WINDOW_US + 1)
    assert rig.owners.stored == 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_unfinished_text_displaces_nothing() -> None:
    rig = Rig()
    big = Exchange("x" * MAX_BYTES, "")
    async with rig.session() as old:
        await old.turn(1)
        assert old.owner.remember(2, big)
        assert not old.owner.remember(1, text(9)) and not old.owner.remember(0, text(9))
    async with rig.session(hello("s1", 1)) as new:
        assert turns(new.owner.context) == [1]


@pytest.mark.parametrize(("offered", "restored"), [(1, [5, 1]), (2, []), (3, [3]), (4, [3, 4])])
async def test_nothing_is_restored_across_a_gap(offered: int, restored: list[int]) -> None:
    rig = Rig()
    async with rig.session() as first:
        await first.turn(1)
        assert first.owner.remember(1, text(5))
    async with rig.session(hello("s1", 1)) as old:
        for number in range(1, offered + 1):
            await old.turn(number)
            if number == 2:  # The text that the turn had before goes too.
                assert not old.owner.remember(2, Exchange("x" * MAX_BYTES, "y"))
    async with rig.session(hello("s2", offered)) as new:
        assert turns(new.owner.context) == restored


async def test_text_dropped_for_its_size_is_a_gap_too() -> None:
    rig = Rig()
    async with rig.session() as first:
        await first.turn(1)
    async with rig.session(hello("s1", 1)) as old:
        for number, size in ((1, MAX_BYTES - 20), (2, 50), (3, 1)):
            await old.turn(number)
            assert old.owner.remember(number, Exchange(f"heard {number}", "x" * size))
        await old.turn(4)
    # Turn 1 made room for the later ones. What came before it would fit, but after a gap.
    async with rig.session(hello("s2", 4)) as new:
        assert turns(new.owner.context) == [2, 3, 4]


async def test_two_households_reconnect_in_turns() -> None:
    rig = Rig()
    async with rig.session() as a, rig.session(principal="robot-b") as b:
        await a.turn(1)
        await b.turn(1)
        turn = b.session.start(2, waiting, "cancel")
        async with rig.session(hello("s1", 1)) as again:
            assert a.transport.closed == [1008]
            assert b.session.live(turn) and not b.transport.closed
            assert again.owner.confirm()
            async with rig.link("robot-b") as thief:
                assert await thief.greet(hello("s2", 1)) == "context"
                assert not b.session.live(turn) and again.owner.open
