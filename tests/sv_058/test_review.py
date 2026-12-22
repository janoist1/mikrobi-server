import asyncio
from collections import deque
from types import SimpleNamespace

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
        ("backpressured", 0, 0, 0),
    ],
)
async def test_abort_times(scenario: str, received: int, fenced: int, stopped: int) -> None:
    run = Run(scenario, seed=1)
    await exchange(run)
    marks = run.trace.server
    if scenario == "backpressured":
        assert 0 < run.trace.blocked_us <= 250_000
        received = fenced = stopped = marks["server_first_opus"] + run.trace.blocked_us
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
        when = received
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


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["_ready", "_callback"])
async def test_unsupported_loop(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    from unittest.mock import Mock

    from tests.harness.clock import settle

    loop = asyncio.get_running_loop()
    fake = Mock(spec=["create_future", "call_soon"])
    fake.create_future = loop.create_future
    if missing == "_callback":
        fake._ready = []

    def schedule(callback: object, target: object, idle: asyncio.Future[None]) -> object:
        idle.set_result(None)
        return Mock(spec=["cancel"])

    fake.call_soon.side_effect = schedule
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: fake)
    with pytest.raises(RuntimeError, match=missing):
        await settle()


@pytest.mark.asyncio
async def test_work_scheduled_while_settle_looks_still_runs_first() -> None:
    """Garbage collection can finalize an async generator, which schedules on the loop."""
    from unittest.mock import Mock

    from tests.harness.clock import _poll

    class Late:
        """The only work in the queue, about to be cancelled. Its look triggers the collection."""

        @property
        def _callback(self) -> object:
            ready.append(work)
            return int

        def cancelled(self) -> bool:
            return True

    work = Mock(_callback=int, cancelled=lambda: False)
    ready: deque[object] = deque([Late(), Late()])
    polls: list[object] = []
    loop = SimpleNamespace(_ready=ready, call_soon=lambda *args: polls.append(args))
    idle = asyncio.get_running_loop().create_future()
    _poll(loop, idle)
    assert work in ready and polls == [(_poll, loop, idle)] and not idle.done()
    ready.clear()
    _poll(loop, idle)
    assert idle.done() and len(polls) == 1


@pytest.mark.asyncio
async def test_executor_denied_and_restored(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from tests.harness.contracts import Port, Scheduler, Services
    from tests.sv_058.other import Other

    class Offload(Other):
        async def serve(self, port: Port, services: Services, clock: Scheduler) -> None:
            await asyncio.to_thread(int)
            await super().serve(port, services, clock)

    loop = asyncio.get_running_loop()
    result = loop.create_future()
    result.set_result(0)
    submit = Mock(return_value=result)
    monkeypatch.setattr(loop, "run_in_executor", submit)
    results = await asyncio.gather(
        exchange(Run("normal", seed=1)),
        exchange(Run("normal", seed=2), Offload()),
        return_exceptions=True,
    )
    assert results[0] is None
    assert isinstance(results[1], AssertionError) and "executor" in str(results[1])
    submit.assert_not_called()
    assert loop.run_in_executor is submit
