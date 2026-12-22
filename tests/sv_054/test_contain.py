"""A blocking call that nothing in this process can interrupt, in the SV-052 child."""

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from mikrobi.providers.cancel.contain import ContainmentError, contained
from mikrobi.runtime_workers import pool
from mikrobi.sessions.core.ports import Effect, Fence
from mikrobi.sessions.core.session import WorkerTimeout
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
    def start(self) -> None:
        self.kill()

    async def wait(self) -> int:
        await super().wait()
        return 0


def in_turn(
    work: Callable[[World, pool.Workers, Fence], Awaitable[None]], child: type[Phantom] = Phantom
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
            pool.Workers(world.clock, blocking=blocking) as workers,
            world.session.open(),
        ):
            fence = world.session.start(1, turn, "cancel")
            error = await ended
            live = world.session.live(fence)
            world.session.close()
        return error, live

    with pytest.MonkeyPatch.context() as patch:
        (error, live), _ = run(scenario)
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
