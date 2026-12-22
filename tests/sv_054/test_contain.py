"""A blocking call that nothing in this process can interrupt, in the SV-052 child."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from mikrobi.providers.cancel.contain import ContainmentError, contained
from mikrobi.runtime_workers import pool
from mikrobi.sessions.core.ports import Effect, Fence
from mikrobi.sessions.core.session import JOIN_MARGIN_US, WorkerFailed, WorkerTimeout
from tests.sv_054.bench import LATE_US, PASS_US, Loop, run
from tests.sv_054.scenario import Case, World, judge
from tests.sv_054.stages import Phantom, blocking

PROVIDERS = ["asr", "model", "tts"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_contained_call_ends_in_time(provider: str) -> None:
    report, world, loop = judge(Case(((provider, "native"),)))
    assert (loop.max_late, loop.max_pass) == (LATE_US, PASS_US)
    assert not report.failures and world.usable
    [stop] = report.stops
    assert (stop.claimed_us, stop.dispatched_us, stop.exited_us) == (0, 0, 20_000)
    assert report.joined_us == 60_000 and report.reclaimed != "unknown"


@pytest.mark.parametrize("provider", PROVIDERS)
def test_same_call_in_a_thread_fails(provider: str) -> None:
    report, _, _ = judge(Case(((provider, "bare"),)))
    assert report.failures == ("local quiescence never happened",)


def test_expiry_of_the_call_aborts_the_turn_in_time() -> None:
    report, world, _ = judge(Case((("asr", "native"),), trigger="provider"))
    assert not report.failures and world.peer.sent[-1] == "cancel"
    assert report.stops[0].dispatched_us == 0


def test_child_that_the_kernel_keeps_fails() -> None:
    report, _, _ = judge(Case((("asr", "native"),), exit_us=2_000_000))
    assert "turn join never happened" in report.failures
    assert "asr worker exit never happened" in report.failures


class Finishing(Phantom):
    """It does its work and exits by itself. `ending` runs right before the pool sees that."""

    ending: Callable[[], object] = staticmethod(lambda: None)
    killed = False

    def start(self) -> None:
        self._loop.arrive(self._exit_us, self._gone.set)

    def kill(self) -> None:
        self.killed = True
        super().kill()

    async def wait(self) -> int:
        await super().wait()
        self.ending()
        return 0


def in_turn(
    work: Callable[[World, pool.Workers, Fence], Awaitable[None]],
    child: type[Phantom] = Phantom,
    *,
    loaded: bool = True,
    slots: int = 1,
) -> tuple[World, BaseException | None, bool]:
    """Run work as the only member of a live turn. Return its error and if the turn lived on."""
    worlds: list[World] = []

    async def scenario(loop: Loop) -> tuple[BaseException | None, bool]:
        world = World(loop, Case(), patch)
        worlds.append(world)
        ended: asyncio.Future[BaseException | None] = loop.create_future()

        async def warm(effect: Effect) -> Phantom:
            return child(loop, 5_000)

        async def turn(fence: Fence) -> str:
            try:
                await work(world, workers, fence)
            except BaseException as error:
                ended.set_result(error)
                raise
            ended.set_result(None)
            await asyncio.Event().wait()
            return "end"

        patch.setattr(pool, "prewarm", warm)
        async with (
            pool.Workers(world.clock, blocking=blocking, child_slots=slots) as workers,
            world.session.open(),
        ):
            fence = world.session.start(1, turn, "cancel")
            error = await ended
            live = world.session.live(fence)
            world.session.close()
        return error, live

    with pytest.MonkeyPatch.context() as patch:
        late_us, pass_us = (LATE_US, PASS_US) if loaded else (0, 0)
        (error, live), _ = run(scenario, late_us=late_us, pass_us=pass_us)
    return worlds[0], error, live


async def call(
    world: World, workers: pool.Workers, fence: Fence, effect: Effect = blocking
) -> None:
    await contained(world.session, workers.bind(world.session), fence, "asr", 1_000_000, effect)


def test_finished_call_releases_its_hook() -> None:
    async def twice(world: World, workers: pool.Workers, fence: Fence) -> None:
        await call(world, workers, fence)
        assert world.session.on_cancel(fence, "asr", lambda _: None)

    _, error, live = in_turn(twice, Finishing)
    assert error is None and live


def test_expired_call_fences_the_turn() -> None:
    world, error, live = in_turn(call)
    assert isinstance(error, WorkerTimeout) and not live
    assert world.session.trace.markers["server_asr_cancel_dispatched"] is not None


def test_refused_worker_leaves_turn_and_hook_usable() -> None:
    async def refused(world: World, workers: pool.Workers, fence: Fence) -> None:
        with pytest.raises(ContainmentError, match="worker refused"):
            await call(world, workers, fence, lambda: None)
        assert world.session.on_cancel(fence, "asr", lambda _: None)

    _, error, live = in_turn(refused)
    assert error is None and live


def test_busy_provider_class_is_refused() -> None:
    async def second(world: World, workers: pool.Workers, fence: Fence) -> None:
        assert world.session.on_cancel(fence, "asr", lambda _: None)
        with pytest.raises(ContainmentError, match="provider unavailable"):
            await call(world, workers, fence)
        assert workers.usage == (0, 0)

    _, error, live = in_turn(second)
    assert error is None and live


def markers(world: World) -> set[str]:
    return {name for name in world.session.trace.markers if "_cancel_" in name}


def noted(started: list[Phantom], child: type[Phantom] = Phantom) -> type[Phantom]:
    """The same child, listed once it starts."""

    class Noted(child):  # type: ignore[misc, valid-type]
        def start(self) -> None:
            started.append(self)
            super().start()

    return Noted


def test_abort_before_the_child_starts_marks_nothing() -> None:
    started: list[Phantom] = []

    async def withdrawn(world: World, workers: pool.Workers, fence: Fence) -> None:
        world.loop.call_soon(world.session.peer_cancel, fence, "ack")
        await call(world, workers, fence)

    world, error, live = in_turn(withdrawn, noted(started))
    assert isinstance(error, asyncio.CancelledError) and not live
    assert not started and not markers(world)


def unsent(world: World) -> bool:
    """The class and the aggregate say that the abort sent no cancel."""
    marks = world.session.trace.markers
    names = ("server_asr_cancel_dispatched", "server_cancel_dispatch_complete")
    return all(marks[name] is None for name in names)


@pytest.mark.parametrize("loaded", [False, True])
def test_abort_after_the_exit_sends_no_cancel(loaded: bool) -> None:
    """The pool has seen the exit, but the caller has not resumed yet."""
    children: list[Finishing] = []

    async def crossed(world: World, workers: pool.Workers, fence: Fence) -> None:
        [child] = workers._idle
        assert isinstance(child, Finishing)
        children.append(child)
        abort = world.session.peer_cancel
        child.ending = lambda: world.loop.call_soon(abort, fence, "ack")
        await call(world, workers, fence)

    world, error, live = in_turn(crossed, Finishing, loaded=loaded)
    assert isinstance(error, asyncio.CancelledError) and not live
    assert not children[0].killed and unsent(world)


def test_deadline_that_passes_before_the_start_sends_no_cancel() -> None:
    started: list[Phantom] = []

    async def expired(world: World, workers: pool.Workers, fence: Fence) -> None:
        limit = world.clock.now + JOIN_MARGIN_US + 1
        await contained(world.session, workers.bind(world.session), fence, "asr", limit, blocking)

    world, error, live = in_turn(expired, noted(started))
    assert isinstance(error, WorkerTimeout) and not live
    assert not started and unsent(world)


def test_child_that_cannot_start_sends_no_cancel() -> None:
    class Broken(Phantom):
        def start(self) -> None:
            raise OSError

    world, error, live = in_turn(call, Broken)
    assert isinstance(error, WorkerFailed) and not live
    assert unsent(world)


@pytest.mark.parametrize("loaded", [False, True])
def test_two_calls_of_one_class_start_one_child(loaded: bool) -> None:
    started: list[Phantom] = []

    async def both(world: World, workers: pool.Workers, fence: Fence) -> None:
        calls = (call(world, workers, fence) for _ in range(2))
        first, second = await asyncio.gather(*calls, return_exceptions=True)
        assert first is None and len(started) == 1
        assert isinstance(second, ContainmentError) and "provider" in str(second)
        assert workers.usage == (0, 0)

    _, error, live = in_turn(both, noted(started, Finishing), loaded=loaded, slots=2)
    assert error is None and live


def test_cancelled_caller_leaves_after_the_exit() -> None:
    """The pool gives a native call 5 ms before it kills. Under full load the exit is then
    too late for the pool, see the next test."""

    async def limited(world: World, workers: pool.Workers, fence: Fence) -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await call(world, workers, fence)
        assert workers.usage == (0, 0)
        hook = world.session.on_cancel(fence, "asr", lambda _: None)
        assert hook is not None and hook.release()

    world, error, live = in_turn(limited, loaded=False)
    assert error is None and live
    assert not markers(world)


def test_cancelled_caller_under_full_load_ends_the_turn() -> None:
    async def limited(world: World, workers: pool.Workers, fence: Fence) -> None:
        async with asyncio.timeout(0.05):
            await call(world, workers, fence)

    world, _, live = in_turn(limited)
    # The pool killed for the caller. The later abort sent no cancel of its own.
    assert not live and world.session.trace.markers["server_asr_cancel_dispatched"] is None


def test_repeated_cancellation_does_not_leave_the_child() -> None:
    async def impatient(world: World, workers: pool.Workers, fence: Fence) -> None:
        task = asyncio.create_task(call(world, workers, fence))
        await world.clock.delay(50_000)
        for _ in range(3):
            assert task.cancel()
            await asyncio.sleep(0)
        assert workers.usage == (0, 1)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert workers.usage == (0, 0)

    _, error, live = in_turn(impatient, loaded=False)
    assert error is None and live


def test_abort_while_a_cancelled_caller_waits_is_marked() -> None:
    async def crossed(world: World, workers: pool.Workers, fence: Fence) -> None:
        world.loop.call_later(0.03, world.session.peer_cancel, fence, "ack")
        async with asyncio.timeout(0.03):
            await call(world, workers, fence)

    world, _, live = in_turn(crossed)
    assert not live and world.session.trace.markers["server_asr_cancel_dispatched"] is not None


class Kept(Phantom):
    """The kernel does not report the exit in time."""

    def kill(self) -> None:
        self._loop.arrive(300_000, self._gone.set)


def test_caller_leaves_a_child_that_stays_to_the_turn() -> None:
    async def limited(world: World, workers: pool.Workers, fence: Fence) -> None:
        async with asyncio.timeout(0.05):
            await call(world, workers, fence)

    world, _, live = in_turn(limited, Kept)
    # The kill was sent for the caller, before the turn ended. The abort sent none.
    assert not live and world.session.trace.markers["server_asr_cancel_dispatched"] is None


@pytest.mark.parametrize(("after_us", "marked"), [(4_000, True), (8_000, False)])
def test_abort_marks_only_the_kill_that_it_sends(after_us: int, marked: bool) -> None:
    """The caller gives up at 92 ms, and the pool kills its child 5 ms later."""

    async def limited(world: World, workers: pool.Workers, fence: Fence) -> None:
        at = 0.092 + after_us / 1e6
        world.loop.call_later(at, world.session.peer_cancel, fence, "ack")
        async with asyncio.timeout(0.092):
            await call(world, workers, fence)

    world, _, live = in_turn(limited, Kept, loaded=False)
    markers = world.session.trace.markers
    assert not live and "server_asr_cancel_dispatched" in markers
    assert (markers["server_asr_cancel_dispatched"] is not None) is marked


@pytest.mark.parametrize("loaded", [False, True])
@pytest.mark.parametrize("limit_us", range(94_000, 122_000, 1_000))
def test_marker_tells_whose_kill_was_sent(limit_us: int, loaded: bool) -> None:
    """The caller gives up at about the time of the abort, also in its very instant."""
    order: list[str] = []

    class Witness(Phantom):
        def kill(self) -> None:
            order.append("kill")
            super().kill()

    async def crossed(world: World, workers: pool.Workers, fence: Fence) -> None:
        def abort() -> None:
            order.append("abort")
            world.session.peer_cancel(fence, "ack")

        world.loop.call_later(0.1, abort)
        async with asyncio.timeout(limit_us / 1e6):
            await call(world, workers, fence)

    world, _, _ = in_turn(crossed, Witness, loaded=loaded)
    if world.session.local_deadline_us is not None and "abort" in order:
        marked = world.session.trace.markers.get("server_asr_cancel_dispatched")
        assert (marked is not None) is (order[:2] == ["abort", "kill"])


def test_abort_in_the_instant_after_the_kill_of_the_caller_is_not_marked() -> None:
    """Both fall on one time stamp. Only the order tells that the abort sent nothing."""
    at: list[float] = []

    async def crossed(world: World, workers: pool.Workers, fence: Fence) -> None:
        def abort() -> None:
            at.append(world.loop.time())
            world.session.peer_cancel(fence, "ack")

        class Crossing(Kept):
            def kill(self) -> None:
                if not at:
                    at.append(self._loop.time())
                    self._loop.call_soon(abort)
                super().kill()

        [child] = workers._idle
        child.__class__ = Crossing
        async with asyncio.timeout(0.05):
            await call(world, workers, fence)

    world, _, live = in_turn(crossed, Kept, loaded=False)
    assert not live and at[0] == at[1] and unsent(world)


def test_provider_class_taken_during_the_start_is_refused() -> None:
    started: list[Phantom] = []

    async def second(world: World, workers: pool.Workers, fence: Fence) -> None:
        admission = workers.bind(world.session)
        acquire = admission.try_acquire

        def crossed(*args: Any) -> pool.Lease | None:
            assert world.session.on_cancel(fence, "asr", lambda _: None)
            return acquire(*args)

        admission.try_acquire = crossed  # type: ignore[method-assign, assignment]
        with pytest.raises(ContainmentError, match="provider unavailable"):
            await contained(world.session, admission, fence, "asr", 1_000_000, blocking)
        assert workers.usage == (0, 0)

    _, error, live = in_turn(second, noted(started), loaded=False)
    assert error is None and live and not started
