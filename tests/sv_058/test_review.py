import asyncio

import pytest

from tests.harness.fixtures import Run
from tests.harness.scenario import exchange
from tools.bench.replay.__main__ import record


@pytest.mark.asyncio
async def test_timeout_denominator() -> None:
    run = Run("timed-out", seed=1)
    await exchange(run)
    row = record(run, "server")
    assert row["cohort"] == "button"
    assert row["markers"]["server"]["server_asr_final"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario,received,fenced,stopped",
    [
        ("cancelled", 1, 1, 3001),
        ("timed-out", 50001, 50001, 50001),
        ("disconnected", 1, 1, 1),
        ("backpressured", 25001, 25001, 25001),
    ],
)
async def test_abort_times(scenario: str, received: int, fenced: int, stopped: int) -> None:
    run = Run(scenario, seed=1)
    await exchange(run)
    marks = run.trace.server
    assert marks["server_abort_received"] == received
    assert marks["server_abort_turn_fenced"] == fenced
    assert marks["server_abort_output_dropped"] == fenced
    assert marks["server_abort_local_work_stopped"] == stopped
    assert marks["server_workers_reclaimed"] == stopped
    if scenario != "backpressured":
        assert (
            marks["server_asr_cancel_dispatched"]
            == marks["server_cancel_dispatch_complete"]
            == received
        )
        assert marks["server_asr_cancel_completed"] == stopped
    if scenario != "disconnected":
        when = 26001 if scenario == "backpressured" else received
        assert run.trace.ack_at == when
        for key in ("received", "turn_fenced", "output_dropped", "local_work_stopped"):
            assert run.trace.device[f"device_abort_{key}"] == when


@pytest.mark.asyncio
async def test_followup_after_cancel() -> None:
    run = Run("cancelled", seed=3)
    await exchange(run)
    assert run.trace.wire.count("D.listen_open") == 2
    assert run.followup.outcome == "ok"
    assert (
        run.followup.device["device_listen_started"]
        > run.trace.server["server_asr_cancel_completed"]
    )
    assert run.trace.wire[-1] == "D.goodbye"


@pytest.mark.asyncio
async def test_ambiguous_ha() -> None:
    run = Run("ambiguous-ha", seed=1)
    await exchange(run)
    assert run.trace.outcome == "failed"
    for journal in (run.storage, run.ha):
        assert journal.attempts == journal.committed == [1]


@pytest.mark.asyncio
async def test_nested_asr_still_finishes() -> None:
    from tests.harness.doubles import Provider

    run = Run("normal", seed=1)

    class Nested(Provider):
        async def recognize(self, samples: int) -> int:
            async def hop(depth: int) -> int:
                if not depth:
                    return await Provider.recognize(self, samples)
                return await asyncio.create_task(hop(depth - 1))

            return await hop(10)

    run.asr = Nested(run.clock, 3000)
    await exchange(run)
    assert run.trace.outcome == "ok" and run.trace.server["server_asr_final"] == 3001
