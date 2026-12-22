import asyncio
import ssl

import pytest

from tests.harness.fixtures import SCENARIOS, Run
from tests.harness.loopback import wss_exchange
from tests.harness.scenario import exchange
from tests.sv_058.other import Other


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_other_server(scenario: str) -> None:
    run = Run(scenario, seed=5)
    await exchange(run, Other())
    check_other(run)


def check_other(run: Run) -> None:
    success = run.scenario in ("normal", "ambiguous-ha")
    probe = run.scenario in ("cancelled", "timed-out", "backpressured")
    assert run.trace.wire.count("D.media") == 1 + probe
    assert run.trace.wire.count("S.media") == 2 * (success + probe)
    if success or probe:
        trace = run.followup if probe else run.trace
        assert trace.played == 960
        assert (
            trace.device["device_playback_drained"] - trace.device["device_first_downlink_accepted"]
            == 40000
        )
    assert (
        run.trace.outcome
        == {
            "normal": "ok",
            "ambiguous-ha": "failed",
            "cancelled": "cancelled",
            "timed-out": "expired",
            "disconnected": "failed",
            "backpressured": "busy",
        }[run.scenario]
    )
    if run.scenario == "backpressured":
        assert run.trace.queued == 1 and 0 < run.trace.blocked_us <= 250_000
        assert run.trace.ack_at == run.trace.server["server_abort_received"]
    assert run.trace.high_water <= 8


FAULTS = [
    ("cancelled", "restart", "turn task after stop"),
    ("cancelled", "brief restart", "turn task after stop"),
    ("timed-out", "working reader", "turn task after stop"),
    ("cancelled", "over budget", "FEN-7: stop budget exceeded"),
    ("backpressured", "late abort", "writer bound"),
    ("cancelled", "cancel failure", "server failed with ASR pending"),
    ("cancelled", "live stop", "turn task still alive"),
    ("cancelled", "backdated stop", "stop stamp"),
    ("cancelled", "missing stop", "missing stop"),
    ("normal", "duplicate", "MED-5"),
    ("cancelled", "no fence", "FEN-6"),
    ("cancelled", "late text", "FEN-1"),
    ("cancelled", "late media", "FEN-1"),
    ("cancelled", "after goodbye", "FEN-1"),
    ("normal", "double dispatch", "HA attempts"),
    ("ambiguous-ha", "retry", "HA attempts"),
    ("normal", "retry store", "storage attempts"),
    ("backpressured", "unbounded", "writer bound"),
    ("backpressured", "concurrent writes", "writer bound"),
    ("normal", "leak", "leaked task"),
    ("normal", "server failure", "server rejected"),
    ("normal", "wrong stage", "stage mismatch"),
    ("disconnected", "ignore loss", "loss unobserved"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario,fault,reason", FAULTS)
async def test_reject_fault(scenario: str, fault: str, reason: str) -> None:
    run = Run(scenario, seed=3)
    if fault == "retry store":
        run.storage.ambiguous = True
    before = asyncio.all_tasks()
    with pytest.raises(AssertionError, match=reason):
        await exchange(run, Other(fault))
    assert asyncio.all_tasks() == before and not run.active and not run.clock.pending
    if fault == "cancel failure":
        assert run.trace.late == 1


type TLS = tuple[ssl.SSLContext, ssl.SSLContext]


def test_gate_provisions_verified_tls(loopback_tls: TLS) -> None:
    client, server = loopback_tls
    assert client.check_hostname and client.verify_mode == ssl.CERT_REQUIRED
    assert server.protocol == ssl.PROTOCOL_TLS_SERVER
    # Complete a real verified handshake without requiring a bind.
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    source, sink = ssl.MemoryBIO(), ssl.MemoryBIO()
    a = client.wrap_bio(incoming, outgoing, server_hostname="127.0.0.1")
    b = server.wrap_bio(source, sink, server_side=True)
    for _ in range(10):
        for peer, output, other in ((a, outgoing, source), (b, sink, incoming)):
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                pass
            if output.pending:
                other.write(output.read())
        if a.version() and b.version():
            return
    pytest.fail("TLS did not negotiate")


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("second", [False, True])
async def test_verified_wss(loopback_tls: TLS, scenario: str, second: bool) -> None:
    run = Run(scenario, seed=1)
    if second:
        await wss_exchange(run, *loopback_tls, Other())
        check_other(run)
    else:
        await wss_exchange(run, *loopback_tls)
        other = Run(scenario, seed=1)
        await exchange(other)
        assert run.trace.wire == other.trace.wire
        assert run.trace.device == other.trace.device and run.trace.server == other.trace.server
        assert run.trace.outcome == other.trace.outcome


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario,fault,reason",
    [
        *(
            row
            for row in FAULTS
            if row[0] in ("cancelled", "timed-out", "backpressured", "disconnected")
        ),
        ("normal", "server failure", "server rejected"),
        ("normal", "duplicate", "MED-5"),
    ],
)
async def test_wss_fault(loopback_tls: TLS, scenario: str, fault: str, reason: str) -> None:
    with pytest.raises(AssertionError, match=reason):
        await wss_exchange(Run(scenario, seed=1), *loopback_tls, Other(fault))


@pytest.mark.asyncio
async def test_abort_boundaries_are_independent() -> None:
    run = Run("cancelled", seed=1)
    await exchange(run, Other("slow cleanup"))
    marks = run.trace.server
    assert marks["server_abort_received"] == 1
    assert marks["server_abort_turn_fenced"] == run.trace.ack_at == 101
    assert marks["server_asr_cancel_completed"] == 3001
    assert marks["server_abort_local_work_stopped"] == 5001


@pytest.mark.asyncio
async def test_teardown_budget_preserves_failure() -> None:
    run = Run("cancelled", seed=3)
    run.asr.latency = 100_001
    before = asyncio.all_tasks()
    with pytest.raises(AssertionError, match="server failed with ASR pending") as error:
        await exchange(run, Other("cancel failure"))
    assert "teardown exceeded virtual budget" in error.value.__notes__
    assert run.clock.now == 100_000
    assert asyncio.all_tasks() == before and not run.active and not run.clock.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["rearm", "legal cleanup"])
async def test_session_after_stop(variant: str) -> None:
    run = Run("cancelled", seed=1)
    loop = asyncio.get_running_loop()
    factory = loop.get_task_factory()
    await exchange(run, Other(variant))
    assert loop.get_task_factory() is factory
    check_other(run)
    stop = run.trace.server["server_abort_local_work_stopped"]
    assert stop == (93001 if variant == "legal cleanup" else 3001)
    assert run.followup.device["device_listen_started"] > 100001


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["rearm", "legal cleanup"])
async def test_wss_session_after_stop(loopback_tls: TLS, variant: str) -> None:
    run = Run("cancelled", seed=1)
    await wss_exchange(run, *loopback_tls, Other(variant))
    check_other(run)


@pytest.mark.asyncio
async def test_error_of_the_driver_is_not_hidden_by_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*_: object) -> None:
        raise TypeError("driver bug")

    monkeypatch.setattr("tests.harness.scenario.listen", fail)
    with pytest.raises(TypeError, match="driver bug") as error:
        await exchange(Run("normal", seed=1), Other())
    assert "EOFError" in error.value.__notes__


@pytest.mark.asyncio
async def test_new_reader_takes_the_ack_after_the_stop(loopback_tls: TLS) -> None:
    for wss in (False, True):
        run = Run("timed-out", seed=1)
        if wss:
            await wss_exchange(run, *loopback_tls, Other("stop before ack"))
        else:
            await exchange(run, Other("stop before ack"))
        check_other(run)


@pytest.mark.asyncio
async def test_both_assertions() -> None:
    from tests.harness.observe import Observation
    from tests.harness.scenario import supervise

    async def fail(message: str) -> None:
        raise AssertionError(message)

    watch = Observation(Run("normal", seed=1))
    with pytest.raises(AssertionError, match="server failure") as error:
        await supervise(
            watch,
            asyncio.create_task(fail("server failure")),
            asyncio.create_task(fail("device failure")),
        )
    assert "AssertionError device failure" in error.value.__notes__
