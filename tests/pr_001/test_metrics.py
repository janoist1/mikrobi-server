from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.pr_001.validator import (
    JsonObject,
    derive_row,
    load_object,
    nearest_rank,
    validate_record,
    validate_registry,
)

ROOT = Path(__file__).resolve().parents[2]
METRICS = ROOT / "contracts/metrics"


@pytest.fixture
def registry() -> JsonObject:
    return load_object(METRICS / "metrics.v1.json")


def example(name: str) -> JsonObject:
    return load_object(METRICS / "examples" / f"{name}.json")


def test_registry_is_consistent(registry: JsonObject) -> None:
    server_scorecard = (ROOT / "docs/SCORECARD.md").read_text()
    validate_registry(registry, server_scorecard)


@pytest.mark.parametrize("end", ["server_packet_received", "recorder_wake_phrase_end"])
def test_rejects_cross_clock_interval(registry: JsonObject, end: str) -> None:
    registry["intervals"]["wake_to_first_uplink"]["end"] = end
    with pytest.raises(ValueError, match="different clock domains"):
        validate_registry(registry, (ROOT / "docs/SCORECARD.md").read_text())
    with pytest.raises(ValueError, match="different clock domains"):
        derive_row(registry, "wake_to_first_uplink", [example("wake")["record"]])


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
            "background_teardown",
            {"target_lte_us": 1000000},
            130000,
        ),
        "server_abort_to_workers_reclaimed": (
            "background_teardown",
            {"target_lte_us": 1000000},
            500000,
        ),
    }
    for name, (tier, limit, duration) in expected.items():
        assert intervals[name]["tier"] == tier
        assert intervals[name]["gate"] == {"max": limit}
        assert derive_row(registry, name, [record])["max_us"] == duration


@pytest.mark.parametrize("name", ["wake", "follow_up", "abort", "missing_marker"])
def test_hand_computed_rows(registry: JsonObject, name: str) -> None:
    vector = example(name)
    record = vector["record"]
    expected = vector["expected_row"]
    validate_record(registry, record)
    assert derive_row(registry, expected["interval"], [record]) == expected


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
    row = derive_row(registry, "opus_to_socket_write", [complete, missing])
    assert (row["attempted"], row["valid"], row["missing"], row["failures"]) == (2, 1, 1, 1)
    assert (row["median_us"], row["p95_us"], row["p99_us"], row["max_us"]) == (5000,) * 4
    del missing["markers"]["server"]["server_socket_write"]
    validate_record(registry, missing)
    with pytest.raises(ValueError, match="applicable marker is absent"):
        derive_row(registry, "opus_to_socket_write", [missing])


def test_equal_offsets_are_valid_and_reversed_offsets_fail(registry: JsonObject) -> None:
    record = example("wake")["record"]
    device = record["markers"]["device"]
    device["device_first_uplink_write"] = device["device_wake_detected"]
    assert derive_row(registry, "wake_to_first_uplink", [record])["median_us"] == 0
    device["device_first_uplink_write"] -= 1
    with pytest.raises(ValueError, match="end precedes start"):
        derive_row(registry, "wake_to_first_uplink", [record])


def test_interval_rejects_wrong_cohort(registry: JsonObject) -> None:
    with pytest.raises(ValueError, match="inapplicable interval"):
        derive_row(registry, "wake_to_first_uplink", [example("follow_up")["record"]])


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
        derive_row(registry, "wake_to_first_uplink", [record])


def test_even_median_and_attempt_outcomes(registry: JsonObject) -> None:
    first = example("wake")["record"]
    second = example("wake")["record"]
    second.update(attempt=2, ordinal=2, outcome="expired")
    second["markers"]["device"]["device_first_uplink_write"] += 1
    row = derive_row(registry, "wake_to_first_uplink", [first, second])
    assert (row["attempted"], row["valid"], row["failures"]) == (2, 2, 1)
    assert (row["median_us"], row["p95_us"], row["p99_us"], row["max_us"]) == (
        90000.5,
        90001,
        90001,
        90001,
    )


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


def test_corpus_has_synthetic_hungarian_cohorts(registry: JsonObject) -> None:
    corpus = load_object(METRICS / "corpus.v1.json")
    assert corpus["revision"] == "corpus-v1.0-proposed"
    assert corpus["language"] == "hu-HU" and corpus["synthetic_only"] is True
    fixtures = corpus["fixtures"]
    assert len({fixture["id"] for fixture in fixtures}) == len(fixtures) >= 20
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
