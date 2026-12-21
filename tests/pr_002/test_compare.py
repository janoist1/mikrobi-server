import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.pr_001.validator import JsonObject, load_object
from tools.compare.__main__ import main
from tools.compare.join import REGISTRY, join
from tools.compare.report import report

ROOT = Path(__file__).resolve().parents[2] / "contracts/metrics"
WRITE = "opus_to_socket_write"
AUDIBLE = "speech_end_to_audible_answer"
UPLINK = "wake_to_first_uplink"


def trace(clock: str, attempt: int = 1, **changes: object) -> JsonObject:
    record: JsonObject = load_object(ROOT / "examples/wake.json")["record"]
    record.update(attempt=attempt, turn=attempt, ordinal=attempt)
    record["markers"]["recorder"] = {
        "recorder_speech_end": 21,
        "recorder_first_audible_answer": 100021,
    }
    record["markers"] = {clock: record["markers"][clock]}
    return record | changes


def row(result: JsonObject, interval: str = WRITE) -> JsonObject:
    data: JsonObject = result["blocks"]["warm/wake/ordinary"][0]["intervals"][interval]
    assert data["attempts"] == data["valid"] + data["missing"] + data["failed"]
    return data


def test_injective_out_of_order_join() -> None:
    devices = [trace("device", n) for n in (1, 2)]
    servers = [trace("server", n) for n in (2, 1)]
    servers[0]["markers"]["server"]["server_socket_write"] += 2000
    joined = join(devices, servers, [trace("recorder", 2)])
    assert joined.counts["server"]["paired"] == 2
    assert joined.counts["recorder"]["unpaired_attempts"] == 1
    assert "recorder" not in joined.turns[0]["markers"]
    assert joined.turns[1]["markers"]["server"]["server_socket_write"] == 1507001
    assert devices[0]["markers"].keys() == {"device"}
    result = report(joined)
    assert row(result)["median_us"] == 6000
    assert row(result, UPLINK)["median_us"] == 90000
    assert row(result, AUDIBLE)["median_us"] == 100000
    assert row(result, AUDIBLE)["missing"] == 1


@pytest.mark.parametrize(
    "key",
    [
        "run",
        "attempt",
        "session",
        "turn",
        "stream",
        "sequence",
        "start",
        "count",
        "domain",
        "environment",
        "absent",
    ],
)
def test_mismatched_ids(key: str) -> None:
    peer = trace("server")
    if key in {"start", "count"}:
        peer["samples"][key] += 1
    elif key == "domain":
        peer["samples"]["domain"] = "recorder"
    elif key == "environment":
        peer["environment"]["fixture_id"] += 1
    elif key == "absent":
        del peer["samples"]
    else:
        peer[key] += 1
    acoustic = peer | {"markers": trace("recorder")["markers"]}
    joined = join([trace("device")], [peer], [acoustic])
    for clock in ("server", "recorder"):
        assert joined.counts[clock]["unpaired_records"] == 1
        assert joined.counts[clock]["unpaired_attempts"] == 1
        assert clock not in joined.turns[0]["markers"]
        assert joined.counts[clock]["mismatched"] == int(key not in {"run", "attempt"})
    assert row(report(joined))["median_us"] is None


@pytest.mark.parametrize("clock", ["device", "server", "recorder"])
def test_ambiguous_turn_rejects_even_exact_candidate(clock: str) -> None:
    inputs = {source: [trace(source)] for source in ("device", "server", "recorder")}
    inputs[clock].append(trace(clock, 2, turn=1, stream=3))
    joined = join(inputs["device"], inputs["server"], inputs["recorder"])
    rejected = "server" if clock == "device" else clock
    assert joined.counts[rejected]["paired"] == 0
    assert joined.counts[rejected]["unpaired_records"] == len(inputs[rejected])
    assert len(joined.turns) == len(inputs["device"])


def test_duplicate_attempt_cannot_pair_twice() -> None:
    peer = trace("server")
    joined = join([trace("device")], [peer, peer], [])
    assert joined.counts["server"]["ambiguous"] == 1
    assert joined.counts["server"]["unpaired_records"] == 2
    duplicate = join([trace("device"), trace("device")], [peer], [])
    assert duplicate.counts["server"]["paired"] == 0
    assert row(report(duplicate, [WRITE]))["attempts"] == 1


def legacy(clock: str, attempt: int, ordinal: int, run: int = 1) -> JsonObject:
    record = trace(clock, attempt, ordinal=ordinal, run=run)
    for field in ("session", "turn", "stream", "sequence", "samples"):
        del record[field]
    return record


def test_legacy_repeated_ordinals_and_unpaired_spans() -> None:
    devices = [legacy("device", n, n) for n in (1, 2, 3)]
    servers = [
        legacy("server", 7, 2),
        legacy("server", 8, 1),
        legacy("server", 9, 2),
        legacy("server", 10, 3, 2),
    ]
    joined = join(devices, servers, [], legacy=True)
    assert joined.counts["server"] == dict(
        paired=1, ambiguous=1, mismatched=0, unpaired_attempts=2, unpaired_records=3
    )
    assert ["server" in turn["markers"] for turn in joined.turns] == [True, False, False]
    summary = row(report(joined))
    assert (summary["attempts"], summary["valid"], summary["missing"]) == (3, 1, 2)
    assert row(report(join(devices, [], [], legacy=True), [WRITE]))["p95_us"] is None
    devices[1]["ordinal"] = 1
    assert join(devices, servers, [], legacy=True).counts["server"]["paired"] == 0
    assert join(devices, servers, []).counts["server"]["paired"] == 0


def test_failed_and_censored_attempts_preserve_observations() -> None:
    outcomes = ["failed", "busy", "expired", "cancelled", "empty", "ok"]
    devices = [trace("device", i, outcome=value) for i, value in enumerate(outcomes, 1)]
    servers = [trace("server", i, outcome=value) for i, value in enumerate(outcomes, 1)]
    servers[0]["markers"]["server"]["server_socket_write"] += 1
    for server in servers[1:5]:
        server["markers"]["server"]["server_socket_write"] = None
    summary = row(report(join(devices, servers, [])))
    assert (summary["attempts"], summary["failed"], summary["missing"], summary["valid"]) == (
        6,
        3,
        2,
        1,
    )
    assert summary["outcomes"] == dict.fromkeys(outcomes, 1)
    assert summary["observed"] == 2
    assert summary["median_us"] == 5000.5
    assert summary["max_us"] == 5001


def durations(values: list[int]) -> JsonObject:
    devices = [trace("device", n) for n in range(1, len(values) + 1)]
    for device, duration in zip(devices, values, strict=True):
        device["markers"]["device"]["device_first_uplink_write"] = 200001 + duration
    return row(report(join(devices, [], []), [UPLINK]), UPLINK)


def test_outlier_hand_ranks() -> None:
    data = durations([99999, *range(19)])
    assert [data[k] for k in ("median_us", "p95_us", "p99_us", "max_us")] == [9.5, 18, 99999, 99999]


@given(st.lists(st.integers(0, 100000), min_size=1, max_size=70))
def test_p95_definition(values: list[int]) -> None:
    p95 = durations(values)["p95_us"]
    target = 95 * len(values)
    assert 100 * sum(v < p95 for v in values) < target <= 100 * sum(v <= p95 for v in values)


def test_matched_baseline_only() -> None:
    device = trace("device")
    base = report(join([device], [], []))
    device["environment"].update(server_revision=2, slot_role="candidate")
    device["markers"]["device"]["device_first_uplink_write"] -= 10
    current = join([device], [], [])
    assert set(row(report(current, baseline=base), UPLINK)["delta"].values()) == {-10}
    for key, value in [("fixture_id", 4), ("load", "mixed"), ("block", 3)]:
        other = trace("device")
        other["environment"][key] = value
        assert set(row(report(join([other], [], []), baseline=base), UPLINK)["delta"].values()) == {
            None
        }
    assert row(report(current, [WRITE], base))["delta"]["median_us"] is None


def test_cohort_and_tool_separation() -> None:
    devices = [
        trace("device"),
        trace("device", 2, cohort="cold"),
        trace("device", 3, reply_class="tool"),
    ]
    result = report(join(devices, [], []), [AUDIBLE, WRITE])
    assert set(result["blocks"]) == {"warm/wake/ordinary", "cold/wake/ordinary", "warm/wake/tool"}
    tool_intervals = result["blocks"]["warm/wake/tool"][0]["intervals"]
    assert AUDIBLE not in tool_intervals
    assert tool_intervals[WRITE]["missing"] == 1
    devices[0]["environment"]["fixture_id"] = 1
    with pytest.raises(ValueError):
        report(join(devices, [], []))


def test_clock_ownership_and_order(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        join([trace("server")], [], [])
    device = trace("device")
    device["markers"]["device"]["device_first_uplink_write"] = 1
    with pytest.raises(ValueError):
        report(join([device], [], []))

    monkeypatch.setitem(REGISTRY["intervals"][UPLINK], "end", "server_socket_write")
    with pytest.raises(ValueError, match="clock"):
        report(join([trace("device")], [trace("server")], []), [UPLINK])


def test_cli_numeric_and_redacted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "synthetic.json"
    source.write_text(json.dumps([trace("device")]))
    args = ["report", str(source), "--interval", UPLINK]
    assert main(args) == 0
    result = capsys.readouterr().out
    assert row(json.loads(result), UPLINK)["valid"] == 1
    assert "session" not in result and "markers" not in result
    baseline = tmp_path / "baseline.json"
    baseline.write_text(result)
    assert main([*args, "--baseline", str(baseline), "--markdown"]) == 0
    table = capsys.readouterr().out
    assert UPLINK in table and "90000" in table and "p95" in table
    assert "unpaired_attempts" in table and "server|0|0|0|1|0" in table
    for invalid in [
        json.dumps([trace("device", counters={"synthetic_extra": 1})]),
        '{"run":1,"run":1}',
        "[null]",
    ]:
        source.write_text(invalid)
        assert main(args) != 0
        captured = capsys.readouterr()
        assert captured.out == "" and "synthetic" not in captured.err


def test_failure_seen_only_by_server() -> None:
    result = report(
        join([trace("device")], [trace("server", outcome="expired")], [trace("recorder")])
    )
    for interval in (WRITE, AUDIBLE):
        scored = row(result, interval)
        assert scored["outcomes"]["expired"] == scored["failed"] == scored["observed"] == 1
        assert scored["valid"] == 0


def test_absent_is_not_null_and_zero_duration_is_valid() -> None:
    server = trace("server")
    server["markers"]["server"]["server_socket_write"] = 1500001
    assert row(report(join([trace("device")], [server], [])))["median_us"] == 0
    del server["markers"]["server"]["server_socket_write"]
    with pytest.raises(ValueError, match="absent"):
        report(join([trace("device")], [server], []), [WRITE])


def test_duplicate_json_members_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "synthetic.json"
    valid = json.dumps([trace("device")])
    source.write_text(valid.replace('"run": 1', '"run": 1, "run": 1'))
    assert main(["report", str(source)]) == 2
    assert capsys.readouterr().out == ""


def test_cli_legacy_inputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["report", "--legacy"]
    for i, clock in enumerate(("device", "server", "recorder"), 1):
        path = tmp_path / f"{clock}.json"
        path.write_text(json.dumps([legacy(clock, i, 3)]))
        if clock != "device":
            args.append("--server" if clock == "server" else "--acoustic")
        args.append(str(path))
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert row(result)["valid"] == row(result, AUDIBLE)["valid"] == 1


def test_unpaired_inputs_still_validated() -> None:
    with pytest.raises(ValueError, match="unknown field"):
        join([trace("device")], [trace("server", 2, counters={"synthetic_extra": 1})], [])


def test_same_session_turn_in_separate_runs() -> None:
    devices = [trace("device", run=n) for n in (1, 2)]
    servers = [trace("server", run=n) for n in (2, 1)]
    joined = join(devices, servers, [])
    assert joined.counts["server"]["paired"] == 2
    assert row(report(joined))["valid"] == 2
