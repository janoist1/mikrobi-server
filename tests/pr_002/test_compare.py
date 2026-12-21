import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tools.compare.__main__ import main
from tools.compare.join import REGISTRY, join
from tools.compare.report import report
from tools.metrics.contract import JsonObject, load_object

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
    assert data["attempts"] == data["valid_not_failed"] + data["missing"] + data["failed"]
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
    assert (summary["attempts"], summary["valid_not_failed"], summary["missing"]) == (3, 1, 2)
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
    assert (
        summary["attempts"],
        summary["failed"],
        summary["missing"],
        summary["valid_not_failed"],
    ) == (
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


def block(count: int, **environment: object) -> list[JsonObject]:
    devices = [trace("device", n) for n in range(1, count + 1)]
    for device in devices:
        device["environment"].update(environment)
    return devices


def test_matched_baseline_only() -> None:
    base = report(join(block(20, provider_class="legacy", build_profile="legacy"), [], []))
    devices = block(
        21,
        provider_class="managed",
        model_manifest_revision=2,
        firmware_revision=2,
        server_revision=2,
        build_profile="release",
        slot_role="candidate",
    )
    for device in devices:
        device["markers"]["device"]["device_first_uplink_write"] -= 10
    current = join(devices, [], [])
    assert set(row(report(current, baseline=base), UPLINK)["delta"].values()) == {-10}
    for key, value in [("fixture_id", 4), ("load", "mixed"), ("block", 3), ("board", "t25s")]:
        other = block(20, **{key: value})
        scored = row(report(join(other, [], []), baseline=base), UPLINK)
        assert set(scored["delta"].values()) == {None}
        assert scored["baseline_candidates"] == scored["mismatched_fields"] == 1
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
    assert row(json.loads(result), UPLINK)["valid_not_failed"] == 1
    assert "session" not in result and "markers" not in result
    baseline = tmp_path / "baseline.json"
    baseline.write_text(result)
    assert main([*args, "--baseline", str(baseline), "--markdown"]) == 0
    table = capsys.readouterr().out
    assert UPLINK in table and "90000" in table and "p95" in table
    assert "scope" in table and "gate_pass" in table and table.count(UPLINK) == 2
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
        assert scored["valid_not_failed"] == 0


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
    assert row(result)["valid_not_failed"] == row(result, AUDIBLE)["valid_not_failed"] == 1


def test_unpaired_inputs_still_validated() -> None:
    with pytest.raises(ValueError, match="unknown field"):
        join([trace("device")], [trace("server", 2, counters={"synthetic_extra": 1})], [])


def test_same_session_turn_in_separate_runs() -> None:
    devices = [trace("device", run=n) for n in (1, 2)]
    servers = [trace("server", run=n) for n in (2, 1)]
    joined = join(devices, servers, [])
    assert joined.counts["server"]["paired"] == 2
    assert row(report(joined))["valid_not_failed"] == 2


def test_registry_resolves_interval_artifact() -> None:
    assert REGISTRY["intervals"][UPLINK]["start"] == "device_wake_detected"


def test_legacy_contradictory_media() -> None:
    device = trace("device")
    result = join([device], [trace("server", sequence=3)], [], legacy=True)
    assert result.counts["server"]["mismatched"] == 1


@pytest.mark.parametrize(
    "key,value",
    [
        ("origin", "voice"),
        ("cohort", "cold"),
        ("reply_class", "direct"),
        ("planned_reply_class", "tool"),
    ],
)
def test_join_classification_mismatch(key: str, value: str) -> None:
    result = join([trace("device")], [trace("server") | {key: value}], [])
    assert result.counts["server"]["mismatched"] == 1


def test_duplicate_device_conflict() -> None:
    with pytest.raises(ValueError, match="conflicting device"):
        join([trace("device"), trace("device", outcome="expired")], [], [])


def test_duplicate_device_discards_measurements() -> None:
    device = trace("device")
    assert row(report(join([device, device], [], [])), UPLINK)["observed"] == 0


def test_multiple_matching_baselines() -> None:
    inputs = join(block(20), [], [])
    base = report(inputs)
    base["blocks"]["warm/wake/ordinary"] *= 2
    scored = row(report(inputs, baseline=base), UPLINK)
    assert scored["delta"]["median_us"] is None
    assert scored["baseline_candidates"] == 2 and scored["mismatched_fields"] == 0


@pytest.mark.parametrize("counts", [(19, 20), (20, 19)])
def test_both_sides_need_minimum(counts: tuple[int, int]) -> None:
    base = report(join(block(counts[0]), [], []))
    scored = row(report(join(block(counts[1]), [], []), baseline=base), UPLINK)
    assert scored["delta"]["median_us"] is None
    assert scored["baseline_attempts"] == counts[0]
    assert scored["minimum_attempts"] == 20


def test_fixture_partition_and_plan() -> None:
    devices = block(40)
    for device in devices:
        device["planned_reply_class"] = "non_tool"
    for device in devices[20:]:
        device["environment"]["fixture_id"] = 4
    devices[0].update(reply_class="unknown", outcome="failed")
    base = report(join(devices, [], []), [UPLINK, AUDIBLE])
    devices[-1]["markers"]["device"]["device_first_uplink_write"] += 50
    result = report(join(devices, [], []), [UPLINK, AUDIBLE], base)
    first, second = result["blocks"]["warm/wake/non_tool"]
    assert first["intervals"][AUDIBLE]["attempts"] == 20
    assert first["intervals"][AUDIBLE]["failed"] == 1
    assert first["intervals"][UPLINK]["delta"]["max_us"] == 0
    assert second["intervals"][UPLINK]["delta"]["max_us"] == 50
    for device in devices:
        device["planned_reply_class"] = "other"
    changed = report(join(devices, [], []), [UPLINK], base)
    scored = changed["blocks"]["warm/wake/other"][0]["intervals"][UPLINK]
    assert scored["delta"]["median_us"] is None
    assert scored["mismatched_fields"] == 1


def test_wake_phrases_separate() -> None:
    devices = block(2)
    devices[1]["environment"]["wake_phrase_id"] = 24
    blocks = report(join(devices, [], []))["blocks"]["warm/wake/ordinary"]
    assert [b["intervals"][UPLINK]["wake_phrase_id"] for b in blocks] == [23, 24]


def test_rejected_declaration_survives_partial_join() -> None:
    servers = [trace("server", markers={"server": {}}), trace("server", 2, sequence=3)]
    result = report(join(block(2), servers, []))
    assert row(result)["missing"] == 2
    assert row(result)["median_us"] is None


@pytest.mark.parametrize("markdown", [False, True])
def test_skipped_request_is_visible(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], markdown: bool
) -> None:
    source = tmp_path / "synthetic.json"
    source.write_text(json.dumps([trace("device", reply_class="tool")]))
    args = ["report", str(source), "--interval", AUDIBLE, "--interval", UPLINK]
    if markdown:
        args.append("--markdown")
    assert main(args) == 3
    output = capsys.readouterr().out
    assert UPLINK in output and AUDIBLE in output
    if markdown:
        assert "reason" in output and f"{AUDIBLE}|1" in output
    else:
        assert json.loads(output)["blocks"]["warm/wake/tool"][0]["skipped"] == {AUDIBLE: 1}


def test_indexed_numeric_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    device = tmp_path / "device.json"
    server = tmp_path / "server.json"
    device.write_text(json.dumps(block(2)))
    args = ["report", str(device), "--server", str(server), "--interval", WRITE]
    invalid = trace("server", 1, outcome="failed")
    del invalid["markers"]["server"]["server_socket_write"]
    server.write_text(json.dumps([trace("server", 2), invalid]))
    assert main(args) == 2
    assert json.loads(capsys.readouterr().err) == {"error": 4, "source": 2, "index": 2}
    invalid["counters"] = {"synthetic_extra": 1}
    server.write_text(json.dumps([invalid]))
    assert main(args) == 2
    assert json.loads(capsys.readouterr().err) == {"error": 3, "source": 2, "index": 1}


def mixed_block(values: list[int], *, clipped: bool = False) -> JsonObject:
    devices, servers, acoustic = [], [], []
    for i, duration in enumerate(values, 1):
        device = trace(
            "device", i, planned_reply_class="non_tool", counters={"clipped_prefixes": 0}
        )
        device["environment"]["fixture_id"] = (3, 4, 6, 7, 8)[(i - 1) % 5]
        peer = trace(
            "recorder",
            i,
            environment=device["environment"],
            planned_reply_class="non_tool",
            counters={"clipped_prefixes": 0},
        )
        peer["markers"]["recorder"]["recorder_first_audible_answer"] = 21 + duration
        devices.append(device)
        servers.append(peer | {"markers": trace("server", i)["markers"]})
        acoustic.append(peer)
    if clipped:
        devices[0]["counters"]["clipped_prefixes"] = 1
    return report(join(devices, servers, acoustic), [AUDIBLE])


def test_pooled_mixed_fixture_gate() -> None:
    values = [1000000] * 10 + [2000000] * 8 + [2500000, 4000000]
    result = mixed_block(values)
    pooled = result["pooled"]["warm/wake"]
    assert len(pooled) == 1
    score = pooled[0]["intervals"][AUDIBLE]
    assert score["scope"] == 2 and score["attempts"] == score["observed"] == 20
    assert score["median_us"] == 1500000 and score["p95_us"] == 2500000
    assert score["gate_pass"] == 1
    fixtures = result["blocks"]["warm/wake/non_tool"]
    assert len(fixtures) == 5
    for fixture in fixtures:
        row_data = fixture["intervals"][AUDIBLE]
        assert row_data["scope"] == 1 and row_data["attempts"] == 4
        assert row_data["delta"]["median_us"] is None
        assert row_data["gate_pass"] is None


@pytest.mark.parametrize(
    "values,expected",
    [
        ([1000000] * 19, None),
        ([1500001] * 20, 0),
        ([1000000] * 18 + [2500001] * 2, 0),
    ],
)
def test_pooled_limits(values: list[int], expected: int | None) -> None:
    score = mixed_block(values)["pooled"]["warm/wake"][0]["intervals"][AUDIBLE]
    assert score["gate_pass"] == expected


def test_pooled_wake_phrase_and_block_boundaries() -> None:
    devices = block(40)
    for i, device in enumerate(devices):
        device["environment"].update(block=1 + i // 20, wake_phrase_id=23 + i % 2)
    pooled = report(join(devices, [], []), [UPLINK, WRITE])["pooled"]["warm/wake"]
    assert sorted(
        (b["environment"]["block"], r["wake_phrase_id"], r["attempts"])
        for b in pooled
        if (r := b["intervals"].get(UPLINK))
    ) == [(1, 23, 10), (1, 24, 10), (2, 23, 10), (2, 24, 10)]
    assert [b["intervals"][WRITE]["attempts"] for b in pooled if WRITE in b["intervals"]] == [
        20,
        20,
    ]


def test_pooled_failure_and_missing_observation() -> None:
    devices = block(20)
    devices[0]["outcome"] = "failed"
    failed = report(join(devices, [], []), [UPLINK])["pooled"]["warm/wake"][0]["intervals"][UPLINK]
    assert failed["observed"] == 20 and failed["gate_pass"] == 0
    devices[0]["outcome"] = "ok"
    devices[0]["markers"]["device"]["device_first_uplink_write"] = None
    missing = report(join(devices, [], []), [UPLINK])["pooled"]["warm/wake"][0]["intervals"][UPLINK]
    assert missing["missing"] == 1 and missing["gate_pass"] is None


def test_pooled_clipped_answer_fails() -> None:
    result = mixed_block([1000000] * 20, clipped=True)
    assert result["pooled"]["warm/wake"][0]["intervals"][AUDIBLE]["gate_pass"] == 0


def test_pooled_wake_p95_is_strict() -> None:
    devices = block(20)
    for device in devices[-2:]:
        device["markers"]["device"]["device_first_uplink_write"] = 400001
    result = report(join(devices, [], []), [UPLINK])
    score = result["pooled"]["warm/wake"][0]["intervals"][UPLINK]
    assert score["p95_us"] == 200000
    assert score["gate_pass"] == 0
