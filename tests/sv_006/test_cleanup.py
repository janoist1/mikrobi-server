"""Two nested cleanup awaits end inside FEN-7's 100 ms with every supported delay together."""

from asyncio import Event, TaskGroup, gather, get_running_loop
from collections.abc import Callable

import pytest

from mikrobi.providers.asr.phrases import PhraseSet
from mikrobi.providers.asr.turn import Recognition
from mikrobi.sessions.core.ports import Child, Fence, TurnWork
from tests.harness.clock import settle
from tests.sv_006.test_races import nested_cleanup
from tests.sv_006.test_session import make, waiting
from tests.sv_012.bench import SCOPE, Manual
from tests.sv_052.test_limits import CAUSES, ChargedClock, TimedPeer

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.parametrize("cause", CAUSES),
    pytest.mark.parametrize("member", [False, True]),
]


async def measure(
    clock: ChargedClock, cause: str, member: bool
) -> tuple[int, list[int], list[int], int]:
    """Abort work with two cleanup awaits. Return its end, the close and the timeouts."""
    peer = TimedPeer(clock)
    session = make(peer, clock)
    cleaned: list[int] = []
    work = in_turn(session.spawn, nested_cleanup(clock, cleaned), member)
    async with session.open():
        turn = session.start(1, work, "stop")
        await settle()
        assert CAUSES[cause](session, turn)
        await clock.advance(500_000)
        marks = session.trace.markers
        start, stop = marks["server_abort_received"], marks["server_abort_local_work_stopped"]
        assert start is not None and stop is not None and len(cleaned) == 1
        # Only the acknowledgement window of a kept socket is still open.
        assert clock.pending == (cause == "local" and not peer.closed)
        timeouts = session.trace.counters.get("timeouts", 0)
        return stop - start, list(peer.ended), list(peer.closed), timeouts


def in_turn(spawn: Callable[[Fence, Child], bool], cleanup: Child, member: bool) -> TurnWork:
    async def work(turn: Fence) -> str:
        if member:
            assert spawn(turn, cleanup)
            return await waiting(turn)
        await cleanup(turn)
        return "end"

    return work


async def test_two_cleanup_awaits_end_at_the_limit(cause: str, member: bool) -> None:
    """The timer is due at 20 ms and wakes at 40. Six passes of 10 ms follow.

    They are the timer's own task, one per cleanup await, the member's
    completion, the group's exit and the owner's callback. Nothing is spare.
    """
    assert await measure(ChargedClock(), cause, member) == (100_000, [50_000], [1011], 1)


async def test_interrupted_cleanup_may_end_until_the_overrun(cause: str, member: bool) -> None:
    """Both are interrupted at 20 ms. Only work still there at 30 ms loses the socket."""
    clock = ChargedClock()
    clock.lag, clock.cost = 0, 1_500
    assert await measure(clock, cause, member) == (29_000, [], [], 0)
    clock = ChargedClock()
    clock.lag, clock.cost = 0, 2_500
    assert await measure(clock, cause, member) == (35_000, [30_000], [1011], 1)


async def test_overrun_is_seen_when_the_late_timer_wakes(cause: str, member: bool) -> None:
    """Work that ends at 35 ms, before the timer of 20 ms wakes at 40, keeps the socket."""
    clock = ChargedClock()
    release = Event()

    async def cleanup(_: Fence) -> None:
        try:
            await Event().wait()
        finally:
            await release.wait()

    peer = TimedPeer(clock)
    session = make(peer, clock)
    async with session.open():
        turn = session.start(1, in_turn(session.spawn, cleanup, member), "stop")
        await settle()
        assert CAUSES[cause](session, turn)
        clock.cost = 0
        await clock.advance(35_000)
        release.set()
        await settle()
        marks = session.trace.markers
        start, stop = marks["server_abort_received"], marks["server_abort_local_work_stopped"]
        assert start is not None and stop == start + 35_000
        assert not peer.closed and not session.trace.counters.get("timeouts", 0)


async def test_composed_cleanup_is_outside_the_contract(cause: str, member: bool) -> None:
    """A gather takes more passes than are counted. The socket still ends in time."""
    clock = ChargedClock()

    async def cleanup(_: Fence) -> None:
        loop = get_running_loop()
        try:
            await Event().wait()
        finally:
            try:
                await gather(loop.create_future(), loop.create_future())
            finally:
                await gather(loop.create_future(), loop.create_future())

    peer = TimedPeer(clock)
    session = make(peer, clock)
    async with session.open():
        turn = session.start(1, in_turn(session.spawn, cleanup, member), "stop")
        await settle()
        assert CAUSES[cause](session, turn)
        await clock.advance(500_000)
        marks = session.trace.markers
        start, stop = marks["server_abort_received"], marks["server_abort_local_work_stopped"]
        assert start is not None and stop is not None
        # The real join time is recorded, the abort itself stays inside FEN-7.
        assert stop - start == 120_000 and peer.ended == [50_000]
        assert peer.closed == [1011] and session.trace.counters["timeouts"] == 1


async def test_a_stalled_recognition_ends_inside_the_limit(cause: str, member: bool) -> None:
    """SV-012's member leaves a TaskGroup, whose children are cancelled only once."""
    clock = ChargedClock()
    clock.lag = 0
    peer = TimedPeer(clock)
    session = make(peer, clock)
    recognizer = Manual()
    recognizer.gates["begin"].clear()

    async def recognize(turn: Fence) -> None:
        heard = Recognition(session, clock, turn, recognizer, PhraseSet(SCOPE))
        await heard.finish(voiced_us=1)

    async with session.open():
        turn = session.start(1, in_turn(session.spawn, recognize, member), "stop")
        await settle()
        assert CAUSES[cause](session, turn)
        clock._charge()  # From the abort on every pass costs 10 ms.
        await clock.advance(500_000)
        marks = session.trace.markers
        start, stop = marks["server_abort_received"], marks["server_abort_local_work_stopped"]
        assert start is not None and stop == start + 70_000 and not peer.closed


async def test_a_group_with_cleanup_awaits_is_outside_the_contract(
    cause: str, member: bool
) -> None:
    """Leaving the group needs two passes more. The socket still ends in time."""
    clock = ChargedClock()
    peer = TimedPeer(clock)
    session = make(peer, clock)
    cleanup = nested_cleanup(clock, [])

    async def grouped(turn: Fence) -> None:
        async with TaskGroup() as group:
            group.create_task(Event().wait())
            await cleanup(turn)

    async with session.open():
        turn = session.start(1, in_turn(session.spawn, grouped, member), "stop")
        await settle()
        assert CAUSES[cause](session, turn)
        await clock.advance(500_000)
        marks = session.trace.markers
        start, stop = marks["server_abort_received"], marks["server_abort_local_work_stopped"]
        assert start is not None and stop == start + 120_000
        assert peer.ended == [50_000] and peer.closed == [1011]
