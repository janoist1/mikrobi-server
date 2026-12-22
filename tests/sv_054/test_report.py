"""The rules of the report at their boundaries, and the refusals of the probe."""

from dataclasses import replace

import pytest

from mikrobi.providers.cancel.report import UNKNOWN, Report, Stop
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
    assert report.accepted == ("2 service-owned name lookups still run",)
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
