"""Every real adapter and a blocked socket inside the limit, at the edge of the envelope.

The numbers are exact: they come from asyncio's own loop with each timer 20 ms
late and each ready pass 10 ms long.
"""

from dataclasses import replace

import pytest

from mikrobi.providers.cancel.report import UNKNOWN
from tests.sv_054.bench import LATE_US, PASS_US
from tests.sv_054.scenario import Case, judge

STALLS = {
    ("asr", "begin"): (10_000, 70_000),
    ("asr", "write"): (10_000, 70_000),
    ("asr", "final"): (10_000, 70_000),
    ("asr", "worker-begin"): (20_000, 70_000),
    ("asr", "worker-write"): (20_000, 70_000),
    ("asr", "worker-final"): (20_000, 70_000),
    ("model", "headers"): (10_000, 40_000),
    ("model", "body"): (10_000, 40_000),
    ("tts", "headers"): (10_000, 40_000),
    ("tts", "body"): (10_000, 40_000),
}
ALL = Case((("asr", "final"), ("model", "body"), ("tts", "body")))
# The shape in production: the recognizer runs in a child of the SV-052 pool.
CONTAINED = Case((("asr", "worker-final"), ("model", "body"), ("tts", "body")))


@pytest.mark.parametrize("trigger", ["peer", "local", "lost", "provider"])
@pytest.mark.parametrize("stall", STALLS, ids="-".join)
def test_each_stalled_adapter(stall: tuple[str, str], trigger: str) -> None:
    """The provider trigger is the adapter's own limit, which fences the turn by itself."""
    report, world, loop = judge(Case((stall,), trigger=trigger))
    assert (loop.max_late, loop.max_pass) == (LATE_US, PASS_US)
    assert not report.failures and not report.accepted
    exited, joined = STALLS[stall]
    assert (report.blocked_us, report.fenced_us, report.dropped_us) == (0, 0, 0)
    assert report.joined_us is not None and report.joined_us <= joined
    [stop] = report.stops
    assert (stop.provider, stop.claimed_us, stop.dispatched_us, stop.exited_us) == (
        stall[0],
        0,
        0,
        exited,
    )
    assert (stop.acknowledged, stop.completed) == (UNKNOWN, UNKNOWN)
    if stall[0] != "asr" or stall[1].startswith("worker-"):
        # A cancel costs the turn only. The robot keeps its connection.
        assert world.usable == (trigger != "lost")


@pytest.mark.parametrize(
    ("late", "busy", "kept"),
    [(LATE_US, PASS_US, False), (19_000, 9_900, False), (10_000, 5_000, True)],
)
def test_only_a_contained_recognizer_keeps_the_connection(late: int, busy: int, kept: bool) -> None:
    """The adapter needs seven passes to join. The session interrupts the cleanup at 20 ms
    and closes the socket if the timer still finds work at 30 ms or later, except for a turn
    with an SV-052 worker. Under full load the late timer finds it at 50 ms, before the join
    at 70 ms. Under half of that load the join at 35 ms wins."""
    report, world, _ = judge(Case((("asr", "worker-final"),)), late_us=late, pass_us=busy)
    assert not report.failures and world.usable
    report, world, _ = judge(Case((("asr", "final"),)), late_us=late, pass_us=busy)
    assert not report.failures and world.usable == kept


@pytest.mark.parametrize("trigger", ["peer", "local", "lost"])
@pytest.mark.parametrize("blocked", ["", "write", "drain", "control", "ack"])
@pytest.mark.parametrize("case", [ALL, CONTAINED], ids=["loop", "worker"])
def test_all_adapters_with_blocked_socket(case: Case, blocked: str, trigger: str) -> None:
    """Two own limits end a blocked write. Without a worker the cleanup limit comes first.
    With one, as in production, only the write cutoff does it."""
    report, _, loop = judge(replace(case, blocked=blocked, trigger=trigger))
    assert (loop.max_late, loop.max_pass) == (LATE_US, PASS_US)
    assert not report.failures
    assert [stop.provider for stop in report.stops] == ["asr", "model", "tts"]
    if trigger != "lost" and blocked in ("drain", "control", "ack"):
        # Interrupt at 20 ms or write cutoff at 60 ms, then the late wake, one pass to
        # abort and one to unblock.
        settled = 90_000 if case is CONTAINED else 50_000
        assert (report.settled_us, report.released_us) == (settled, settled + PASS_US)


def test_drain_of_a_committed_ack_keeps_its_window() -> None:
    """The 250 ms belong to the peer. The abort at their end is not late work of the turn."""
    report, world, _ = judge(replace(ALL, blocked="slow drain"))
    assert world.peer.sent[-1] == "ack" and world.peer.closed == [1011]
    assert not report.failures
    assert (report.settled_us, report.released_us, report.teardown_us) == (10_000, 10_000, 10_000)


def test_idle_loop() -> None:
    report, _, loop = judge(replace(ALL, blocked="ack"), late_us=0, pass_us=0)
    assert loop.max_late == loop.max_pass == 0
    assert not report.failures
    assert (report.joined_us, report.settled_us, report.quiet_us) == (0, 60_000, 60_000)


@pytest.mark.parametrize("case", [ALL, CONTAINED], ids=["loop", "worker"])
@pytest.mark.parametrize(("cleanups", "joined"), [(1, 90_000), (2, 100_000)])
def test_two_cleanup_awaits_fit(case: Case, cleanups: int, joined: int) -> None:
    """Two is the most that the session allows. With a worker the connection survives them."""
    report, world, _ = judge(replace(case, cleanups=cleanups))
    assert not report.failures and report.joined_us == joined
    assert world.usable == (case is CONTAINED)


def test_trickling_gateway_ends_at_its_total_deadline() -> None:
    report, world, _ = judge(Case((("model", "trickle"),), trigger="provider"))
    assert not report.failures and world.peer.sent[-1] == "cancel"


def test_late_recognizer_event_is_refused() -> None:
    report, world, _ = judge(Case((("asr", "final"),)))
    assert (report.stale, report.refused) == (0, 1) and world.peer.sent == ["ack"]


@pytest.mark.parametrize("trigger", ["peer", "provider"])
@pytest.mark.parametrize("provider", ["model", "tts"])
def test_unsent_request_claims_no_dispatch(provider: str, trigger: str) -> None:
    report, _, _ = judge(Case(((provider, "connect"),), trigger=trigger))
    assert not report.failures and not report.stops and not report.accepted


@pytest.mark.parametrize("trigger", ["peer", "provider"])
def test_shared_lookup_is_accepted_but_listed(trigger: str) -> None:
    """One native lookup per endpoint outlives the turn. That is no proof of a quiet process."""
    both = (("model", "lookup"), ("tts", "lookup"))
    for stalls in ((both[0],), (both[1],), both):
        report, _, _ = judge(Case(stalls, trigger=trigger))
        assert not report.failures and not report.stops
        assert report.lookups == len(stalls)
        assert report.accepted == (f"{len(stalls)} service-owned name lookups outlived the turn",)


def test_provider_word_is_reported_only_if_exposed() -> None:
    case = Case((("asr", "final"), ("tts", "body")), exposes=("acknowledged",))
    report, _, _ = judge(case)
    assert not report.failures
    # The doubles acknowledge 200 ms after the abort. Its lateness depends on the pass.
    assert all(200_000 <= int(stop.acknowledged) <= 230_000 for stop in report.stops)
    assert {stop.completed for stop in report.stops} == {UNKNOWN}
    # Nobody knows whether these took effect, so their owner reads them back by ID.
    assert report.uncertain == ("op-asr", "op-tts")
    report, _, _ = judge(replace(case, exposes=("acknowledged", "completed")))
    assert not report.failures and not report.uncertain
