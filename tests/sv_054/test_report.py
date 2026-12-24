"""The rules of the report at their boundaries, and the refusals of the probe."""

import asyncio
from collections.abc import Callable
from dataclasses import replace

import pytest

from mikrobi.providers.cancel.report import UNKNOWN, Report, Stop
from mikrobi.sessions.core.ports import Frame
from tests.sv_006.test_session import Peer
from tests.sv_054.native import last, summary
from tests.sv_054.scenario import Case, World, judge
from tests.sv_054.stages import Trail

STOP = Stop("asr", 100_000, 100_000, 100_000)
GOOD = Report(
    blocked_us=10_000,
    fenced_us=100_000,
    dropped_us=100_000,
    joined_us=100_000,
    settled_us=100_000,
    released_us=100_000,
    teardown_us=30_000,
    quiet_us=100_000,
    stale=0,
    refused=3,
    lookups=0,
    reclaimed=UNKNOWN,
    stops=(STOP,),
)


def test_limits_are_inclusive() -> None:
    assert GOOD.failures == ()
    # A second is the target of a completion, not a gate, and refusals are not publications.
    assert replace(GOOD, stops=(replace(STOP, completed=5_000_000),), reclaimed=9).failures == ()


@pytest.mark.parametrize(
    ("field", "step"),
    [
        ("fenced_us", "fence"),
        ("dropped_us", "output drop"),
        ("joined_us", "turn join"),
        ("settled_us", "control write or transport abort"),
        ("released_us", "blocked write end"),
        ("quiet_us", "local quiescence"),
    ],
)
def test_late_or_missing_step(field: str, step: str) -> None:
    assert replace(GOOD, **{field: 100_001}).failures == (f"{step} after 100001 us",)  # type: ignore[arg-type]
    assert replace(GOOD, **{field: None}).failures == (f"{step} never happened",)  # type: ignore[arg-type]
    assert replace(GOOD, **{field: -1}).failures == (f"{step} 1 us before the receipt",)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        ({"blocked_us": 10_001}, "abort step blocked the loop for 10001 us"),
        ({"teardown_us": 30_001}, "aborted socket released after 30001 us"),
        ({"teardown_us": None}, "aborted socket never released"),
        ({"stale": 1}, "1 stale publications"),
    ],
)
def test_other_rules(change: dict[str, int | None], failure: str) -> None:
    assert replace(GOOD, **change).failures == (failure,)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("stop", "failures"),
    [
        (replace(STOP, claimed_us=100_001), ["asr dispatch marker after 100001 us"]),
        (replace(STOP, claimed_us=None), ["asr dispatch marker never happened"]),
        (
            replace(STOP, claimed_us=0, dispatched_us=0, exited_us=None),
            ["asr worker exit never happened"],
        ),
        (replace(STOP, exited_us=100_001), ["asr worker exit after 100001 us"]),
        (replace(STOP, dispatched_us=None), ["asr dispatch never happened"]),
        (replace(STOP, claimed_us=99_999), ["asr hook claimed its dispatch too early"]),
    ],
)
def test_stop_rules(stop: Stop, failures: list[str]) -> None:
    assert replace(GOOD, stops=(stop,)).failures == tuple(failures)


def test_uncertain_effects_do_not_fail() -> None:
    stops = (
        replace(STOP, operation="a"),
        replace(STOP, operation="b", completed=7),
        STOP,
    )
    report = replace(GOOD, stops=stops)
    assert report.failures == () and report.uncertain == ("a",)


def test_steps_of_a_provider_before_the_receipt() -> None:
    stop = replace(STOP, claimed_us=-2, dispatched_us=-2, exited_us=-1)
    assert replace(GOOD, stops=(stop,)).failures == (
        "asr dispatch marker 2 us before the receipt",
        "asr dispatch 2 us before the receipt",
        "asr worker exit 1 us before the receipt",
    )


def test_lookups_are_listed_and_do_not_fail() -> None:
    report = replace(GOOD, lookups=2)
    assert report.failures == ()
    assert report.accepted == ("2 service-owned name lookups outlived the turn",)
    assert GOOD.accepted == ()


def test_unknown_provider_class_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def misnamed(world: World) -> Report:
        return await world.probe.measure(world.session, {"llm": world.trails["asr"]}, world.abort)

    monkeypatch.setattr(World, "measure", misnamed)
    with pytest.raises(ExceptionGroup) as raised:
        judge(Case((("asr", "final"),)))
    assert raised.group_contains(ValueError, match="^unknown provider class$")


def test_witness_without_a_dispatch_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whoever is expected to stop has to show it, also if the class left no trace at all."""

    async def expecting(world: World) -> Report:
        idle = Trail(world.clock)
        witnesses = {"asr": world.trails["asr"], "tts": idle}
        return await world.probe.measure(world.session, witnesses, world.abort)

    monkeypatch.setattr(World, "measure", expecting)
    report, _, _ = judge(Case((("asr", "final"),)))
    assert report.failures == (
        "tts dispatch marker never happened",
        "tts dispatch never happened",
        "tts worker exit never happened",
    )


def test_nothing_to_abort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(World, "abort", lambda world: None)
    with pytest.raises(ExceptionGroup) as raised:
        judge(Case((("asr", "final"),)))
    # The gateway's own task group wraps whatever ends its scope.
    assert raised.group_contains(RuntimeError, match="^no abort to measure$")


@pytest.mark.parametrize("marker", ["acknowledged", "completed"])
def test_any_marker_makes_a_class_applicable(monkeypatch: pytest.MonkeyPatch, marker: str) -> None:
    """Also a null one: then the aggregate dispatch of the trace is unavailable too."""
    measure = World.measure

    async def expecting(world: World) -> Report:
        world.session.trace.expect((f"server_tts_cancel_{marker}",))
        return await measure(world)

    monkeypatch.setattr(World, "measure", expecting)
    report, world, _ = judge(Case((("model", "body"),)))
    assert world.session.trace.markers["server_cancel_dispatch_complete"] is None
    assert report.failures == (
        "tts dispatch marker never happened",
        "tts dispatch never happened",
        "tts worker exit never happened",
    )


def test_late_result_that_the_session_refuses_is_not_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    measure = World.measure

    async def late(world: World) -> Report:
        world.loop.call_later(0.15, world.published, world.fence, "késő")
        return await measure(world)

    monkeypatch.setattr(World, "measure", late)
    report, world, _ = judge(Case((("model", "body"),)))
    assert not report.failures and (report.stale, report.refused) == (0, 1)
    assert "késő" not in world.peer.sent


@pytest.mark.parametrize("trigger", ["local", "provider"])
def test_socket_that_the_ack_limit_aborts_at_the_last_census(trigger: str) -> None:
    """The peer owes its ack 1 s after the commit. On an idle loop that is the same instant,
    and in which order the two timers fire depends on who found the abort and on how the sum of
    the times rounds. Both orders have to be clean: 1011 is the ack limit, 1000 the normal end."""
    report, world, _ = judge(Case((("asr", "final"),), trigger=trigger), late_us=0, pass_us=0)
    assert world.peer.closed in ([1000], [1011])
    assert not report.failures


def test_lookup_that_ends_before_the_last_census_is_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    measure = World.measure

    async def answered(world: World) -> Report:
        def answer() -> None:
            world.release.set()
            for job in world.loop.jobs:
                job.done.wait()

        world.loop.call_later(0.5, answer)
        return await measure(world)

    monkeypatch.setattr(World, "measure", answered)
    report, _, _ = judge(Case((("model", "lookup"),)))
    assert not report.failures and report.lookups == 1


def test_statistics_of_the_measurement() -> None:
    """As contracts/metrics/README.md has them."""
    times: list[int | None] = [100 * n for n in range(20, 0, -1)]
    assert summary(times) == "valid=20/20 missing=0 p50=1050 p95=1900 p99=2000 max=2000"
    assert summary([3, None, 1]) == "valid=2/3 missing=1 p50=2 p95=3 p99=3 max=3"
    assert summary([None]) == "valid=0/1 missing=1 p50=null p95=null p99=null max=null"
    assert (last([1, 3, 2]), last([1, None]), last([])) == (3, None, None)


class Hasty(Peer):
    """Its transport goes in the instant of the commit, and the drain ends 20 ms later."""

    world: World

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        await super().send(frame, allowed, committed)
        if frame == "ack":
            clock = self.world.clock
            self.world.probe.abort(1011)
            end = clock.now + 20_000
            while clock.now < end:
                try:
                    await clock.delay(end - clock.now)
                except asyncio.CancelledError:
                    continue  # Its session stops the writer, not the transport.


def test_abort_in_the_instant_of_the_commit_is_not_the_settlement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block, peer = World.block, Hasty()

    def known(world: World) -> None:
        peer.world = world
        block(world)

    monkeypatch.setattr(World, "block", known)
    report, _, _ = judge(Case((("model", "body"),)), late_us=0, pass_us=0, peer=peer)
    assert not report.failures and report.settled_us == report.released_us == 0
    assert report.teardown_us == 20_000
