from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tools.metrics.contract import (
    JsonObject,
    derive_row,
    load_object,
    load_registry,
    nearest_rank,
    validate_record,
    validate_registry,
)

ROOT = Path(__file__).resolve().parents[2]
METRICS = ROOT / "contracts/metrics"


@pytest.fixture
def registry() -> JsonObject:
    return load_registry(METRICS / "metrics.v1.json")


def example(name: str) -> JsonObject:
    return load_object(METRICS / "examples" / f"{name}.json")


def score(registry: JsonObject, name: str, records: list[JsonObject]) -> JsonObject:
    return derive_row(registry, name, records, corpus=load_object(METRICS / "corpus.v1.json"))


def test_registry_is_consistent(registry: JsonObject) -> None:
    server_scorecard = (ROOT / "docs/SCORECARD.md").read_text()
    validate_registry(registry, server_scorecard)


def test_registry_resolves_split_intervals(registry: JsonObject) -> None:
    entry = load_object(METRICS / "metrics.v1.json")
    assert entry["intervals"] == {"$ref": "intervals.v1.json#/intervals"}
    interval_artifact = load_object(METRICS / "intervals.v1.json")
    assert interval_artifact["revision"] == entry["revision"]
    assert registry["intervals"] == interval_artifact["intervals"]


@pytest.mark.parametrize("end", ["server_packet_received", "recorder_wake_phrase_end"])
def test_rejects_cross_clock_interval(registry: JsonObject, end: str) -> None:
    registry["intervals"]["wake_to_first_uplink"]["end"] = end
    with pytest.raises(ValueError, match="different clock domains"):
        validate_registry(registry, (ROOT / "docs/SCORECARD.md").read_text())
    with pytest.raises(ValueError, match="different clock domains"):
        score(registry, "wake_to_first_uplink", [example("wake")["record"]])


def test_rejects_unmapped_gate(registry: JsonObject) -> None:
    registry["intervals"]["wake_to_first_uplink"]["scorecard_row"] = "unknown"
    with pytest.raises(ValueError, match="scorecard row"):
        validate_registry(registry, (ROOT / "docs/SCORECARD.md").read_text())


def test_recorder_endpoints_require_one_acquisition(registry: JsonObject) -> None:
    del registry["intervals"]["abort_to_audible_silence"]["same_recording"]
    with pytest.raises(ValueError, match="same recording"):
        validate_registry(registry, (ROOT / "docs/SCORECARD.md").read_text())


def test_abort_tiers_have_distinct_clock_boundaries_and_targets(registry: JsonObject) -> None:
    record = example("abort")["record"]
    intervals = registry["intervals"]
    expected = {
        "abort_to_audible_silence": ("perceived", {"lte_us": 100000}, 90000),
        "device_abort_to_local_work_stopped": ("perceived", {"lte_us": 100000}, 30000),
        "server_abort_to_local_work_stopped": ("perceived", {"lte_us": 100000}, 70000),
        "server_abort_to_cancel_dispatch_complete": (
            "cancel_dispatch",
            {"lte_us": 100000},
            90000,
        ),
        "server_abort_to_workers_reclaimed": (
            "background_teardown",
            {"target_lte_us": 1000000},
            500000,
        ),
        "server_abort_to_tts_cancel_completed": (
            "background_teardown",
            {"target_lte_us": 1000000},
            None,
        ),
    }
    for name, (tier, limit, duration) in expected.items():
        assert intervals[name]["tier"] == tier
        assert intervals[name]["gate"] == {"max": limit}
        assert score(registry, name, [record])["max_us"] == duration


def test_abort_dispatch_over_100_ms_misses_deadline(registry: JsonObject) -> None:
    name = "server_abort_to_cancel_dispatch_complete"
    record = example("abort")["record"]
    record["markers"]["server"]["server_cancel_dispatch_complete"] = 1730001
    record["markers"]["server"]["server_tts_cancel_dispatched"] = 1730001
    observed = score(registry, name, [record])["max_us"]
    assert observed == 130000 > registry["intervals"][name]["gate"]["max"]["lte_us"]


def test_cancel_dispatch_rejects_inconsistent_aggregate(registry: JsonObject) -> None:
    record = example("abort")["record"]
    marks = record["markers"]["server"]
    marks["server_asr_cancel_dispatched"] = marks["server_cancel_dispatch_complete"]
    marks["server_tts_cancel_dispatched"] = 1730001
    with pytest.raises(ValueError, match="inconsistent cancel dispatch aggregate"):
        score(registry, "server_abort_to_cancel_dispatch_complete", [record])


@pytest.mark.parametrize("provider_marks", [{}, {"server_asr_cancel_dispatched": None}])
def test_cancel_dispatch_preserves_missing_provider_evidence(
    registry: JsonObject, provider_marks: JsonObject
) -> None:
    record = example("abort")["record"]
    marks = record["markers"]["server"]
    if not provider_marks:
        del marks["server_tts_cancel_dispatched"]
    marks.update(provider_marks)
    name = "server_abort_to_cancel_dispatch_complete"
    with pytest.raises(ValueError, match="inconsistent cancel dispatch aggregate"):
        score(registry, name, [record])
    marks["server_cancel_dispatch_complete"] = None
    row = score(registry, name, [record])
    assert (row["attempted"], row["valid"], row["missing"], row["max_us"]) == (1, 0, 1, None)


@pytest.mark.parametrize("name", ["wake", "follow_up", "abort", "missing_marker"])
def test_hand_computed_rows(registry: JsonObject, name: str) -> None:
    vector = example(name)
    record = vector["record"]
    expected = vector["expected_row"]
    validate_record(registry, record)
    assert score(registry, expected["interval"], [record]) == expected


def test_late_visible_heard_you_cue_misses_gate(registry: JsonObject) -> None:
    vector = example("late_visible_cue")
    record = vector["record"]
    expected = vector["expected_row"]
    name = expected["interval"]
    interval = registry["intervals"][name]
    assert interval["start"] == "recorder_authoritative_endpoint_received"
    assert interval["end"] == "recorder_panel_heard_you"
    assert interval["same_recording"] is True
    row = score(registry, name, [record])
    assert row == expected
    assert row["median_us"] == 200000 > interval["gate"]["median"]["lte_us"] == 100000


@pytest.mark.parametrize("display", ["dim", "asleep", "sim"])
def test_awake_wake_cohort_rejects_other_display_states(registry: JsonObject, display: str) -> None:
    assert registry["intervals"]["wake_to_visible_ack"]["environment"] == {"display": "awake"}
    record = example("wake")["record"]
    record["cohort"] = "wake_display_awake"
    record["markers"]["recorder"] = {
        "recorder_wake_detected": 3000001,
        "recorder_panel_wake_ack": 3030001,
    }
    record["environment"]["display"] = "awake"
    assert score(registry, "wake_to_visible_ack", [record])["median_us"] == 30000
    record["environment"]["display"] = display
    with pytest.raises(ValueError, match="inconsistent cohort environment"):
        score(registry, "wake_to_visible_ack", [record])


@pytest.mark.parametrize(
    "fixture_id, reply_class",
    [(1, "tool"), (1, "ordinary"), (1, "direct"), (3, "tool"), (3, "unknown")],
)
def test_warm_answer_rejects_tool_and_unclassified_paths(
    registry: JsonObject, fixture_id: int, reply_class: str
) -> None:
    record = example("wake")["record"]
    record["markers"]["recorder"] = {
        "recorder_speech_end": 3000001,
        "recorder_first_audible_answer": 4100001,
    }
    name = "speech_end_to_audible_answer"
    assert score(registry, name, [record])["median_us"] == 1100000
    record["environment"]["fixture_id"] = fixture_id
    record["reply_class"] = reply_class
    with pytest.raises(
        ValueError, match="inapplicable interval|fixture requires a tool classification"
    ):
        score(registry, name, [record])


def test_planned_warm_block_counts_early_asr_timeout(registry: JsonObject) -> None:
    answered = example("wake")["record"]
    answered["planned_reply_class"] = "non_tool"
    answered["markers"]["recorder"] = {
        "recorder_speech_end": 3000001,
        "recorder_first_audible_answer": 4100001,
    }
    timeout = example("wake")["record"]
    timeout.update(
        attempt=2,
        ordinal=2,
        outcome="expired",
        phase="asr",
        reply_class="unknown",
        planned_reply_class="non_tool",
    )
    timeout["markers"]["recorder"] = {
        "recorder_speech_end": 5000001,
        "recorder_first_audible_answer": None,
    }
    row = score(registry, "speech_end_to_audible_answer", [answered, timeout])
    assert (row["attempted"], row["valid"], row["missing"], row["failures"]) == (2, 1, 1, 1)
    assert row["outcomes"]["expired"] == 1
    assert (row["median_us"], row["p95_us"], row["p99_us"], row["max_us"]) == (1100000,) * 4


def test_planned_non_tool_attempt_keeps_unexpected_tool_out_of_timings(
    registry: JsonObject,
) -> None:
    record = example("wake")["record"]
    record.update(planned_reply_class="non_tool", reply_class="tool", outcome="failed")
    record["markers"]["recorder"] = {
        "recorder_speech_end": 3000001,
        "recorder_first_audible_answer": 4100001,
    }
    row = score(registry, "speech_end_to_audible_answer", [record])
    assert (row["attempted"], row["valid"], row["missing"], row["failures"]) == (1, 0, 1, 1)
    assert row["max_us"] is None


@pytest.mark.parametrize(
    "fixture_id, plan, reason",
    [
        (3, "tool", "inapplicable interval"),
        (1, "non_tool", "fixture requires a tool classification"),
    ],
)
def test_warm_non_tool_requires_a_matching_plan_when_supplied(
    registry: JsonObject, fixture_id: int, plan: str, reason: str
) -> None:
    record = example("wake")["record"]
    record.update(planned_reply_class=plan, reply_class="unknown", outcome="expired", phase="asr")
    record["environment"]["fixture_id"] = fixture_id
    with pytest.raises(ValueError, match=reason):
        score(registry, "speech_end_to_audible_answer", [record])


def test_warm_answer_rejects_unknown_corpus_fixture(registry: JsonObject) -> None:
    record = example("wake")["record"]
    record["environment"]["fixture_id"] = 999
    record["markers"]["recorder"] = {
        "recorder_speech_end": 3000001,
        "recorder_first_audible_answer": 4100001,
    }
    with pytest.raises(ValueError, match="fixture is absent from the pinned corpus"):
        score(registry, "speech_end_to_audible_answer", [record])


@pytest.mark.parametrize("location", ["record", "environment", "counters", "markers", "device"])
def test_rejects_unknown_field(registry: JsonObject, location: str) -> None:
    record = example("wake")["record"]
    target = record
    if location != "record":
        target = record["markers"]["device"] if location == "device" else record[location]
    target["extra"] = 1
    with pytest.raises(ValueError, match="unknown field"):
        validate_record(registry, record)


@pytest.mark.parametrize("value", ["synthetic content", 0, True, 2147483648])
def test_rejects_invalid_alias(registry: JsonObject, value: object) -> None:
    record = example("wake")["record"]
    record["environment"]["model_manifest_revision"] = value
    with pytest.raises(ValueError, match="invalid integer"):
        validate_record(registry, record)


def test_rejects_content_like_string(registry: JsonObject) -> None:
    record = example("wake")["record"]
    record["environment"]["provider_class"] = "A synthetic reply"
    with pytest.raises(ValueError, match="invalid enum"):
        validate_record(registry, record)


def test_sample_range_requires_its_own_domain(registry: JsonObject) -> None:
    record = example("wake")["record"]
    del record["samples"]["domain"]
    with pytest.raises(ValueError, match="required field absent: domain"):
        validate_record(registry, record)


@pytest.mark.parametrize(
    "domain, rate, start, count, reason",
    [
        ("capture", 24000, 0, 320, "directional sample rate"),
        ("playout", 16000, 0, 320, "directional sample rate"),
        ("capture", 16000, 4294967294, 2, "exclusive sample end"),
    ],
)
def test_rejects_invalid_directional_sample_ranges(
    registry: JsonObject, domain: str, rate: int, start: int, count: int, reason: str
) -> None:
    record = example("wake")["record"]
    record["samples"].update(domain=domain, rate_hz=rate, start=start, count=count)
    with pytest.raises(ValueError, match=reason):
        validate_record(registry, record)


def test_accepts_last_representable_sample_end(registry: JsonObject) -> None:
    record = example("wake")["record"]
    record["samples"].update(domain="playout", rate_hz=24000, start=4294967294, count=1)
    validate_record(registry, record)


@pytest.mark.parametrize("delayed_packet_receipt", [1090001, 1170001])
def test_last_voice_uses_fixed_pcm_anchor_after_delayed_delivery(
    registry: JsonObject, delayed_packet_receipt: int
) -> None:
    record = example("wake")["record"]
    record["server_capture_samples"] = {"anchor": 160, "last_voiced": 800}
    server = record["markers"]["server"]
    server.update(
        server_first_usable_pcm=1000001,
        server_last_voiced_sample=1040001,
        server_endpoint_decided=1200001,
    )
    assert score(registry, "last_voice_to_endpoint", [record])["median_us"] == 160000
    server["server_last_voiced_sample"] = delayed_packet_receipt
    with pytest.raises(ValueError, match="invalid server capture projection"):
        validate_record(registry, record)


def test_last_voice_stays_unknown_without_anchor(registry: JsonObject) -> None:
    record = example("wake")["record"]
    server = record["markers"]["server"]
    server.update(server_last_voiced_sample=None, server_endpoint_decided=1200001)
    assert score(registry, "last_voice_to_endpoint", [record])["median_us"] is None
    server["server_last_voiced_sample"] = 1040001
    with pytest.raises(ValueError, match="invalid server capture projection"):
        validate_record(registry, record)


def test_duplicate_json_field_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.json"
    path.write_text('{"fixture_id": "synthetic content", "fixture_id": 1}')
    with pytest.raises(ValueError, match="duplicate field"):
        load_object(path)


def test_rejects_zero_marker(registry: JsonObject) -> None:
    record = example("missing_marker")["record"]
    record["markers"]["server"]["server_socket_write"] = 0
    with pytest.raises(ValueError, match="invalid integer"):
        validate_record(registry, record)


def test_missing_marker_cannot_be_zero_or_inherited(registry: JsonObject) -> None:
    complete = example("wake")["record"]
    missing = example("missing_marker")["record"]
    row = score(registry, "opus_to_socket_write", [complete, missing])
    assert (row["attempted"], row["valid"], row["missing"], row["failures"]) == (2, 1, 1, 1)
    assert (row["median_us"], row["p95_us"], row["p99_us"], row["max_us"]) == (5000,) * 4
    del missing["markers"]["server"]["server_socket_write"]
    validate_record(registry, missing)
    with pytest.raises(ValueError, match="applicable marker is absent"):
        score(registry, "opus_to_socket_write", [missing])


def test_equal_offsets_are_valid_and_reversed_offsets_fail(registry: JsonObject) -> None:
    record = example("wake")["record"]
    device = record["markers"]["device"]
    device["device_first_uplink_write"] = device["device_wake_detected"]
    assert score(registry, "wake_to_first_uplink", [record])["median_us"] == 0
    device["device_first_uplink_write"] -= 1
    with pytest.raises(ValueError, match="end precedes start"):
        score(registry, "wake_to_first_uplink", [record])


def test_interval_rejects_wrong_cohort(registry: JsonObject) -> None:
    with pytest.raises(ValueError, match="inapplicable interval"):
        score(registry, "wake_to_first_uplink", [example("follow_up")["record"]])


def test_warm_gates_require_ready_media_and_automatic_short_speech(registry: JsonObject) -> None:
    intervals = registry["intervals"]
    assert intervals["speech_end_to_audible_answer"]["environment"] == {
        "endpoint_mode": "automatic",
        "turn_length": "short",
        "link_cohort": "ready",
    }
    record = example("wake")["record"]
    record["environment"]["capture_state"] = "gated"
    with pytest.raises(ValueError, match="inapplicable interval"):
        score(registry, "wake_to_first_uplink", [record])


def test_even_median_and_attempt_outcomes(registry: JsonObject) -> None:
    first = example("wake")["record"]
    second = example("wake")["record"]
    second.update(attempt=2, ordinal=2, outcome="expired")
    second["markers"]["device"]["device_first_uplink_write"] += 1
    row = score(registry, "wake_to_first_uplink", [first, second])
    assert (row["attempted"], row["valid"], row["failures"]) == (2, 2, 1)
    assert (row["median_us"], row["p95_us"], row["p99_us"], row["max_us"]) == (
        90000.5,
        90001,
        90001,
        90001,
    )


def test_block_rejects_duplicate_attempts(registry: JsonObject) -> None:
    record = example("wake")["record"]
    with pytest.raises(ValueError, match="duplicate attempt"):
        score(registry, "wake_to_first_uplink", [record] * 20)


@pytest.mark.parametrize("field, value", [("block", 2), ("build_profile", "diagnostic")])
def test_block_rejects_incompatible_environment(
    registry: JsonObject, field: str, value: object
) -> None:
    first = example("wake")["record"]
    second = example("wake")["record"]
    second.update(attempt=2, ordinal=2)
    second["environment"][field] = value
    with pytest.raises(ValueError, match="incompatible block"):
        score(registry, "wake_to_first_uplink", [first, second])


def test_block_accepts_distinct_runs_and_fixtures(registry: JsonObject) -> None:
    first = example("wake")["record"]
    second = example("wake")["record"]
    second["run"] = 2
    second["environment"]["fixture_id"] = 4
    assert score(registry, "wake_to_first_uplink", [first, second])["valid"] == 2


def test_warm_wake_scores_each_phrase_separately(registry: JsonObject) -> None:
    records = []
    for attempt in range(1, 41):
        record = example("wake")["record"]
        record.update(attempt=attempt, ordinal=attempt)
        fixture_id, latency = (23, 50000) if attempt <= 20 else (24, 140000)
        record["environment"].update(fixture_id=fixture_id, wake_phrase_id=fixture_id)
        marks = record["markers"]["device"]
        marks["device_first_uplink_write"] = marks["device_wake_detected"] + latency
        records.append(record)
    name = "wake_to_first_uplink"
    with pytest.raises(ValueError, match="incompatible block"):
        score(registry, name, records)
    first = score(registry, name, records[:20])
    second = score(registry, name, records[20:])
    assert (first["wake_phrase_id"], first["valid"], first["attempted"], first["median_us"]) == (
        23,
        20,
        20,
        50000,
    )
    assert (
        second["wake_phrase_id"],
        second["valid"],
        second["attempted"],
        second["median_us"],
    ) == (
        24,
        20,
        20,
        140000,
    )


def test_wake_phrase_fixture_can_supply_phrase_identity(registry: JsonObject) -> None:
    record = example("wake")["record"]
    del record["environment"]["wake_phrase_id"]
    record["environment"]["fixture_id"] = 23
    assert score(registry, "wake_to_first_uplink", [record])["wake_phrase_id"] == 23


@pytest.mark.parametrize(
    "fixture_id, phrase_id, reason",
    [
        (3, None, "wake phrase identity is required"),
        (3, 999, "wake phrase identity is required"),
        (24, 23, "inconsistent wake phrase identity"),
    ],
)
def test_wake_phrase_scoring_requires_consistent_corpus_identity(
    registry: JsonObject, fixture_id: int, phrase_id: int | None, reason: str
) -> None:
    record = example("wake")["record"]
    environment = record["environment"]
    environment["fixture_id"] = fixture_id
    if phrase_id is None:
        del environment["wake_phrase_id"]
    else:
        environment["wake_phrase_id"] = phrase_id
    with pytest.raises(ValueError, match=reason):
        score(registry, "wake_to_first_uplink", [record])


@pytest.mark.parametrize(
    "name, limits",
    [
        (
            "speech_end_to_audible_answer",
            {"median": {"lte_us": 1500000}, "p95": {"lte_us": 2500000}},
        ),
        ("wake_to_first_uplink", {"median": {"lte_us": 100000}, "p95": {"lt_us": 200000}}),
        ("wake_to_visible_ack", {"median": {"lte_us": 50000}}),
        ("resume_to_first_uplink", {"median": {"lte_us": 100000}, "p95": {"lte_m0_ratio": [1, 1]}}),
        ("speaker_tail_to_clean_resume", {"median": {"lte_us": 100000}}),
        ("reset_to_boot_feedback", {"max": {"lte_us": 1000000}}),
        (
            "reset_to_wake_ready",
            {"max": {"lte_us": 2500000}, "median": {"lte_m0_ratio": [75, 100]}},
        ),
        *[
            (f"{clock}_abort_to_{stage}", {"max": {"lte_us": 100000}})
            for clock in ("device", "server")
            for stage in ("output_dropped", "turn_fenced", "local_work_stopped")
        ],
    ],
)
def test_required_gate_limits(registry: JsonObject, name: str, limits: JsonObject) -> None:
    assert registry["intervals"][name]["gate"] == limits


def test_ha_envelope_remains_pending_owner(registry: JsonObject) -> None:
    envelope = registry["ha_reference_envelope"]
    assert envelope == {
        "approval": "pending-owner",
        "scorecard_row": "bounded_load",
        "cohorts": ["mixed_load"],
        "limits": {
            "ha_api_latency_us": {"p95": {"lte": 500000, "lte_m0_ratio": [125, 100]}},
            "available_memory_bytes": {"min": {"gte": 1073741824}},
            "thermal_throttle_events": {"sum": {"lte": 0}},
            "ha_restarts": {"sum": {"lte": 0}},
            "ha_watchdog_events": {"sum": {"lte": 0}},
            "event_loop_lag_us": {"p95": {"lte": 20000}},
            "warmed_rss_growth_percent": {"value": {"lte": 10}},
        },
    }


def test_task_acceptance_stays_open_for_pending_owner_decisions(registry: JsonObject) -> None:
    corpus = load_object(METRICS / "corpus.v1.json")
    assert corpus["approval"] == registry["ha_reference_envelope"]["approval"] == "pending-owner"
    task = (ROOT / "docs/TASKS.md").read_text().split("### PR-001", 1)[1].split("\n### ", 1)[0]
    assert "**Status** Acceptance open pending owner approval" in task


def test_corpus_has_20_additional_hesitation_or_named_entity_cases() -> None:
    corpus = load_object(METRICS / "corpus.v1.json")
    cases = [
        fixture
        for fixture in corpus["fixtures"]
        if fixture["cohort"] in {"hesitation", "named_entity"}
    ]
    assert len({tuple(case["prompt"]) for case in cases}) >= 20


def test_corpus_has_synthetic_hungarian_cohorts(registry: JsonObject) -> None:
    corpus = load_object(METRICS / "corpus.v1.json")
    assert corpus["revision"] == "corpus-v1.0-proposed"
    assert corpus["language"] == "hu-HU" and corpus["synthetic_only"] is True
    fixtures = corpus["fixtures"]
    ids = {fixture["id"] for fixture in fixtures}
    assert len(ids) == len(fixtures)
    assert set(corpus["tool_fixture_ids"]) <= ids
    assert {fixture["cohort"] for fixture in fixtures} >= {
        "short_command",
        "hesitation",
        "named_entity",
        "on_off_confusion",
        "wake_phrase",
        "negative",
    }
    for fixture in fixtures:
        assert fixture.keys() == {"id", "cohort", "prompt", "pauses_ms", "expected_behavior"}
        assert 1 <= fixture["id"] <= registry["field_types"]["alias"]["maximum"]
        assert len(fixture["pauses_ms"]) == len(fixture["prompt"]) - 1
        assert all(400 <= pause <= 900 for pause in fixture["pauses_ms"])
        assert bool(fixture["pauses_ms"]) == (fixture["cohort"] == "hesitation")
        assert fixture["expected_behavior"]


@given(st.lists(st.integers(0, 10000), min_size=1, max_size=130))
def test_nearest_rank_matches_empirical_cdf(values: list[int]) -> None:
    for percentile in (95, 99):
        brute = min(
            candidate
            for candidate in set(values)
            if 100 * sum(value <= candidate for value in values) >= percentile * len(values)
        )
        assert nearest_rank(values, percentile, 100) == brute
