import asyncio
import json
from pathlib import Path

import pytest

from tests.harness.contracts import Port, Scheduler, Services
from tests.harness.doubles import Fault, Provider
from tests.harness.fixtures import Run
from tests.harness.reference import Reference
from tests.harness.scenario import exchange
from tests.harness.transport import duplex, encode
from tests.pr_005.roles import Device
from tools.bench.replay.__main__ import main
from tools.compare.__main__ import main as compare

# Complete ordered wire prefixes, including both handshake messages.
OPEN = "D.hello S.hello_ack D.listen_open D.media D.listen_close"
ANSWER = "S.transcript S.reply_begin S.media_begin S.media S.media_end D.playout S.turn_end"
PROBE = "D.listen_open D.media D.listen_close " + ANSWER + " D.goodbye"
CASES = {
    "normal": (ANSWER + " D.goodbye", 5, 11, "ok"),
    "timed-out": ("S.cancel D.cancelled " + PROBE, 7, 10, "expired"),
    "backpressured": (
        "S.transcript S.reply_begin S.media_begin S.cancel D.cancelled " + PROBE,
        7,
        13,
        "busy",
    ),
    "cancelled": ("D.cancel S.cancelled " + PROBE, 7, 10, "cancelled"),
    "ambiguous-ha": (ANSWER + " D.goodbye", 5, 11, "failed"),
    "disconnected": ("", 3, 10, "failed"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", CASES)
async def test_exact_turn(scenario: str) -> None:
    suffix, device, server, outcome = CASES[scenario]
    run = Run(scenario, seed=7)
    before = asyncio.all_tasks()
    await exchange(run)
    assert asyncio.all_tasks() == before
    assert run.active == 0 and not run.clock.pending
    assert run.trace.wire == (OPEN + " " + suffix).split()
    assert run.trace.outcome == outcome
    assert len(run.trace.device) == device and len(run.trace.server) == server
    # One real port write cancelled before commitment.
    assert run.trace.queued == (1 if scenario == "backpressured" else 0)
    delivered = scenario in ("normal", "ambiguous-ha")
    expected = [1] if delivered else [2] if scenario != "disconnected" else []
    assert run.ha.attempts == run.storage.attempts == expected
    assert run.ha.committed == run.storage.committed == expected
    assert run.trace.played == (480 if delivered else 0)
    assert run.trace.shown == (2 if delivered or scenario == "backpressured" else 0)


@pytest.mark.asyncio
async def test_stage_boundaries() -> None:
    run = Run("normal", seed=3)
    await exchange(run)
    assert run.trace.server == {
        "server_packet_received": 1,
        "server_endpoint_decided": 1,
        "server_asr_final": 3001,
        "server_reply_dispatched": 3001,
        "server_first_model_text": 8001,
        "server_first_speakable_segment": 8001,
        "server_synthesis_requested": 8001,
        "server_first_opus": 15001,
        "server_socket_write": 15001,
        "server_output_drained": 35001,
        "server_workers_reclaimed": 15001,
    }
    assert run.trace.device["device_playback_drained"] == 35001


@pytest.mark.asyncio
async def test_late_completion_after_ack() -> None:
    run = Run("cancelled", seed=1)
    await exchange(run)
    assert run.trace.wire == (OPEN + " D.cancel S.cancelled " + PROBE).split()
    assert run.trace.late == 1
    assert run.trace.server["server_abort_turn_fenced"] == run.trace.ack_at == 1
    assert run.trace.server["server_workers_reclaimed"] == 3001
    assert run.ha.attempts == run.storage.attempts == [2]
    assert not run.trace.shown and not run.trace.played


@pytest.mark.asyncio
async def test_isolated_runs_and_failure() -> None:
    first, other = Run("normal", seed=1), Run("normal", seed=2)
    other.model.fault = Fault.FAIL
    await asyncio.gather(exchange(first), exchange(other))
    assert first.clock.now == 35000 and other.clock.now == 8000
    assert other.trace.outcome == "failed" and first.trace.outcome == "ok"
    assert first.ha.attempts == [1] and not other.ha.attempts


@pytest.mark.parametrize("scenario", CASES)
def test_repeat_and_compare(
    scenario: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def replay(source: str) -> str:
        main([scenario, "--seed", "42", "--source", source])
        return capsys.readouterr().out

    summary = replay("all")
    assert summary == replay("all")
    result = json.loads(summary)
    probe = scenario in ("timed-out", "backpressured", "cancelled")
    assert result["packets"] == {"up": 1 + probe, "down": int(scenario != "disconnected")}
    assert "transcript" not in summary and "payload" not in summary
    for source in ("device", "server"):
        trace = replay(source)
        assert json.loads(trace) == result[source]
        (tmp_path / source).write_text(trace)
    assert compare(["report", str(tmp_path / "device"), "--server", str(tmp_path / "server")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["join"]["server"]["paired"] == 1
    rows = next(iter(report["blocks"].values()))[0]["intervals"]
    if scenario == "timed-out":
        assert rows["endpoint_to_asr_final"]["attempts"] == 1
        assert rows["endpoint_to_asr_final"]["failed"] == 1
        assert rows["endpoint_to_asr_final"]["observed"] == 0
        stamps = result["server"][0]["markers"]["server"]
        assert stamps["server_workers_reclaimed"] - stamps["server_abort_received"] == 0
    elif scenario in ("normal", "ambiguous-ha"):
        assert rows["endpoint_to_asr_final"]["median_us"] == 3000
    else:
        expected = 3000 if scenario == "cancelled" else 0
        assert rows["server_abort_to_workers_reclaimed"]["median_us"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["asr", "model", "tts"])
async def test_deadline_fences_each_provider(stage: str) -> None:
    run = Run("normal", seed=4)
    provider = {"asr": run.asr, "model": run.model, "tts": run.tts}[stage]
    provider.latency = 60_000
    provider.fault = Fault.LATE
    await exchange(run)
    assert run.trace.outcome == "expired" and run.trace.late == 1
    assert run.trace.server[f"server_{stage}_cancel_dispatched"] == 50001
    assert run.trace.server[f"server_{stage}_cancel_completed"] > 50001
    assert run.ha.attempts == run.storage.attempts == [2]
    assert not run.trace.shown and not run.trace.played


@pytest.mark.asyncio
async def test_ambiguous_store_stops_dispatch() -> None:
    run = Run("normal", seed=4)
    run.storage.ambiguous = True
    await exchange(run)
    assert run.trace.outcome == "failed"
    assert run.storage.committed == [1] and not run.ha.attempts


@pytest.mark.asyncio
async def test_refuse_demo_before_providers() -> None:
    run = Run("normal", seed=1)
    device, server = duplex()
    hello = Device().offer | {"type": "hello", "board": "web"}
    await device.send(encode(hello, ""))
    with pytest.raises(AssertionError, match="NEG-6"):
        await Reference().serve(server, run.services(), run.clock)
    assert not run.trace.server and not run.active and not run.ha.attempts


@pytest.mark.asyncio
async def test_cancelled_owner_reaps_worker() -> None:
    run = Run("cancelled", seed=4)
    started = asyncio.Event()
    original = run.asr

    class SignalStart(Provider):
        async def recognize(self, samples: int) -> int:
            started.set()
            return await original.recognize(samples)

    class Interrupted:
        async def serve(self, port: Port, services: Services, clock: Scheduler) -> None:
            worker = asyncio.create_task(Reference().serve(port, services, clock))
            await started.wait()
            worker.cancel()
            await worker

    run.asr = SignalStart(run.clock, 3000)
    before = asyncio.all_tasks()
    with pytest.raises(EOFError):
        await exchange(run, Interrupted())
    assert asyncio.all_tasks() == before and not original.active and not run.clock.pending


def test_replay_rejects_unknown_fields_and_redacts_arguments(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tools.bench.replay.__main__ import record

    with pytest.raises(SystemExit) as error:
        main(["unlisted-fixture", "--seed", "1"])
    assert error.value.code == 2 and "unlisted-fixture" not in capsys.readouterr().err
    run = Run("normal", seed=1)
    run.trace.outcome = "ok"
    run.trace.server["unlisted"] = 1
    with pytest.raises(ValueError):
        record(run, "server")
