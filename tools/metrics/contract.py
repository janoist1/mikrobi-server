"""Executable form of the frozen metrics registry: validation and scoring of synthetic or redacted records."""

import json
from pathlib import Path
from statistics import median
from typing import Any

type JsonObject = dict[str, Any]


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field")
    return fields


def load_object(path: Path) -> JsonObject:
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def load_registry(path: Path) -> JsonObject:
    registry = load_object(path)
    if "$ref" not in registry["intervals"]:
        return registry
    if registry["intervals"] != {"$ref": "intervals.v1.json#/intervals"}:
        raise ValueError("unsupported interval artifact reference")
    artifact = load_object(path.with_name("intervals.v1.json"))
    if artifact["revision"] != registry["revision"]:
        raise ValueError("interval artifact revision mismatch")
    return {**registry, "intervals": artifact["intervals"]}


def interval_clock(registry: JsonObject, interval: JsonObject) -> str:
    """Both endpoints must be owned by one clock, with recorder pairs acquired together."""
    events = registry["events"]
    start = events.get(interval["start"])
    end = events.get(interval["end"])
    if start is None or end is None:
        raise ValueError("unknown interval event")
    clock = start["clock"]
    if clock != end["clock"]:
        raise ValueError("interval endpoints use different clock domains")
    if interval.get("same_recording", False) != (clock == "recorder"):
        raise ValueError("recorder endpoints require the same recording")
    return str(clock)


def validate_registry(registry: JsonObject, server_scorecard: str) -> None:
    rows = registry["scorecard_rows"]
    server_rows = {
        line.split("|")[1].strip()
        for line in server_scorecard.splitlines()
        if line.startswith("| ")
    }
    for row in rows.values():
        if row["scorecard"] == "server" and row["row"] not in server_rows:
            raise ValueError("unlisted server scorecard row")
        if row["scorecard"] not in {"server", "firmware"} or not row["row"]:
            raise ValueError("invalid scorecard row")
    assert registry["revision"] == "metrics-v1.0"
    assert set(registry["clock_domains"]) == {"device", "server", "recorder"}
    assert {domain["unit"] for domain in registry["clock_domains"].values()} == {"us"}
    assert all(event["clock"] in registry["clock_domains"] for event in registry["events"].values())
    assert set(registry["failure_outcomes"]) <= set(registry["outcomes"])
    dispatch = registry["cancel_dispatch"]
    for event_name in [
        dispatch["abort_event"],
        dispatch["aggregate_event"],
        *dispatch["provider_events"],
    ]:
        assert registry["events"][event_name]["clock"] == "server"
    fields = registry["privacy"]["record"]["fields"]
    for event in registry["events"].values():
        assert set(event.get("counters", [])) <= fields["counters"]["fields"].keys()
    environment_fields = fields["environment"]["fields"]
    for cohort, conditions in registry["cohort_environment"].items():
        assert cohort in registry["cohorts"]
        for field, value in conditions.items():
            validate_value(registry, environment_fields[field], value)
    for interval in registry["intervals"].values():
        interval_clock(registry, interval)
        if interval["scorecard_row"] not in rows:
            raise ValueError("interval does not map to a scorecard row")
        if interval["cohorts"] != "all":
            assert set(interval["cohorts"]) <= set(registry["cohorts"])
        assert set(interval.get("origins", [])) <= set(registry["origins"])
        assert set(interval.get("reply_classes", [])) <= set(registry["reply_classes"])
        assert set(interval.get("group_by", [])) <= {
            registry["aggregation"]["wake_phrase"]["environment_field"]
        }
        if "planned_reply_class" in interval:
            assert interval["planned_reply_class"] in registry["planned_reply_classes"]
        for field, value in interval.get("environment", {}).items():
            validate_value(registry, environment_fields[field], value)
        if interval["gate"] is not None:
            assert interval["gate"].keys() <= set(registry["interval_statistics"])
    envelope = registry["ha_reference_envelope"]
    if envelope["scorecard_row"] not in rows:
        raise ValueError("HA envelope does not map to a scorecard row")


def validate_markers(registry: JsonObject, spec: JsonObject, value: object) -> None:
    if not isinstance(value, dict):
        raise ValueError("invalid marker object")
    events = registry[spec["keys_from"]]
    offsets = registry["field_types"][spec["values_ref"]]
    for clock, markers in value.items():
        if clock not in registry["clock_domains"]:
            raise ValueError("unknown field in clock domains")
        if not isinstance(markers, dict):
            raise ValueError("invalid clock marker object")
        for name, offset in markers.items():
            if name not in events or events[name]["clock"] != clock:
                raise ValueError("unknown field for clock domain")
            validate_value(registry, offsets, offset)


def validate_value(registry: JsonObject, spec: JsonObject, value: object) -> None:
    if "ref" in spec:
        spec = {**registry["field_types"][spec["ref"]], **spec}
    if value is None and spec.get("nullable", False):
        return
    match spec["type"]:
        case "integer":
            if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
                raise ValueError("invalid integer")
        case "enum":
            values = registry[spec["values_from"]] if "values_from" in spec else spec["values"]
            if type(value) not in {str, int} or value not in values:
                raise ValueError("invalid enum")
        case "object":
            validate_object(registry, spec["fields"], value)
        case "markers":
            validate_markers(registry, spec, value)
        case _:
            raise ValueError("unknown allowlist type")


def validate_object(registry: JsonObject, fields: JsonObject, value: object) -> None:
    if not isinstance(value, dict):
        raise ValueError("invalid object")
    if value.keys() - fields.keys():
        raise ValueError("unknown field in object")
    for key, spec in fields.items():
        if key in value:
            validate_value(registry, spec, value[key])
        elif spec.get("required", False):
            raise ValueError(f"required field absent: {key}")


def validate_record(registry: JsonObject, record: JsonObject) -> None:
    """Accept only typed allowlisted metadata; do not echo rejected field names or values."""
    validate_value(registry, registry["privacy"]["record"], record)
    conditions = registry["cohort_environment"].get(record["cohort"], {})
    if any(record["environment"][key] != value for key, value in conditions.items()):
        raise ValueError("inconsistent cohort environment")
    if "samples" in record:
        samples = record["samples"]
        limits = registry["sample_ranges"]
        if samples["rate_hz"] not in limits["rates_hz"][samples["domain"]]:
            raise ValueError("invalid directional sample rate")
        if samples["start"] + samples["count"] > limits["exclusive_end_maximum"]:
            raise ValueError("exclusive sample end exceeds uint32")
    validate_capture_projection(registry, record)
    validate_cancel_dispatch(registry, record)


def validate_capture_projection(registry: JsonObject, record: JsonObject) -> None:
    """An observed last-voiced offset must be projected from this stream's fixed PCM anchor."""
    spec = registry["server_capture_projection"]
    marks = record["markers"].get("server", {})
    projected = marks.get(spec["projected_event"])
    if projected is None:
        return
    anchor_us = marks.get(spec["anchor_event"])
    samples = record.get("server_capture_samples")
    if anchor_us is None or samples is None or samples["last_voiced"] < samples["anchor"]:
        raise ValueError("invalid server capture projection")
    elapsed_us = (samples["last_voiced"] - samples["anchor"]) * 1000000 // spec["rate_hz"]
    endpoint = marks.get("server_endpoint_decided")
    if projected != anchor_us + elapsed_us or (endpoint is not None and projected > endpoint):
        raise ValueError("invalid server capture projection")


def validate_cancel_dispatch(registry: JsonObject, record: JsonObject) -> None:
    """Only a complete set of observed applicable dispatches can support a numeric aggregate."""
    spec = registry["cancel_dispatch"]
    marks = record["markers"].get("server", {})
    aggregate = marks.get(spec["aggregate_event"])
    if aggregate is None:
        return
    # Any marker of a provider class, even a null one, makes its dispatch applicable.
    dispatches = [
        marks.get(name)
        for name in spec["provider_events"]
        if any(mark.startswith(name.removesuffix("dispatched")) for mark in marks)
    ]
    start = marks.get(spec["abort_event"])
    if (
        not dispatches
        or None in dispatches
        or aggregate != max(dispatches)
        or (start is not None and min(dispatches) < start)
    ):
        raise ValueError("inconsistent cancel dispatch aggregate")


def duration(record: JsonObject, interval: JsonObject, clock: str) -> int | None:
    """Use this attempt's local offsets only. Missing readings never produce a duration."""
    marks = record["markers"].get(clock, {})
    if interval["start"] not in marks or interval["end"] not in marks:
        raise ValueError("applicable marker is absent")
    start, end = marks[interval["start"]], marks[interval["end"]]
    if start is None or end is None:
        return None
    if end < start:
        raise ValueError("interval end precedes start")
    return int(end - start)


def nearest_rank(values: list[int], numerator: int, denominator: int) -> int:
    rank = (numerator * len(values) + denominator - 1) // denominator
    return sorted(values)[rank - 1]


def duration_summary(registry: JsonObject, values: list[int]) -> JsonObject:
    if not values:
        return dict.fromkeys(("median_us", "p95_us", "p99_us", "max_us"))
    stats = registry["statistics"]
    return {
        "median_us": median(values),
        "p95_us": nearest_rank(values, stats["p95"]["numerator"], stats["p95"]["denominator"]),
        "p99_us": nearest_rank(values, stats["p99"]["numerator"], stats["p99"]["denominator"]),
        "max_us": max(values),
    }


def observed_reply_applies(interval: JsonObject, record: JsonObject) -> bool:
    return "reply_classes" not in interval or record["reply_class"] in interval["reply_classes"]


def applies(interval: JsonObject, record: JsonObject) -> bool:
    cohorts = interval["cohorts"]
    plan = record.get("planned_reply_class")
    reply_eligible = (
        plan == interval["planned_reply_class"]
        if plan is not None and "planned_reply_class" in interval
        else observed_reply_applies(interval, record)
    )
    return (
        (cohorts == "all" or record["cohort"] in cohorts)
        and ("origins" not in interval or record["origin"] in interval["origins"])
        and reply_eligible
        and all(
            record["environment"][key] == value
            for key, value in interval.get("environment", {}).items()
        )
    )


def block_metadata(spec: JsonObject, record: JsonObject) -> tuple[list[object], JsonObject]:
    fixed_record = [record[key] for key in spec["block_record_fields"]]
    fixed_environment = {
        key: value
        for key, value in record["environment"].items()
        if key not in spec["varying_environment_fields"]
    }
    return fixed_record, fixed_environment


def validate_fixture(record: JsonObject, corpus: JsonObject, fixtures: dict[int, str]) -> None:
    environment = record["environment"]
    fixture_id = environment["fixture_id"]
    if environment["corpus_revision"] != corpus["revision"]:
        raise ValueError("incompatible corpus revision")
    if fixture_id not in fixtures:
        raise ValueError("fixture is absent from the pinned corpus")
    if fixture_id in corpus["tool_fixture_ids"] and (
        record.get("planned_reply_class") == "non_tool"
        or record["reply_class"] in {"ordinary", "direct"}
    ):
        raise ValueError("fixture requires a tool classification")


def wake_phrase_group(
    spec: JsonObject, interval: JsonObject, record: JsonObject, fixtures: dict[int, str]
) -> int | None:
    field = spec["environment_field"]
    if field not in interval.get("group_by", []):
        return None
    environment = record["environment"]
    fixture_id = environment[spec["fallback_field"]]
    fixture_phrase = fixture_id if fixtures[fixture_id] == spec["fixture_cohort"] else None
    phrase = environment.get(field, fixture_phrase)
    if phrase is None or fixtures.get(phrase) != spec["fixture_cohort"]:
        raise ValueError("wake phrase identity is required")
    if fixture_phrase is not None and phrase != fixture_phrase:
        raise ValueError("inconsistent wake phrase identity")
    return int(phrase)


def validate_block(
    registry: JsonObject, interval: JsonObject, records: list[JsonObject], corpus: JsonObject
) -> int | None:
    block = registry["aggregation"]
    fixtures = {fixture["id"]: fixture["cohort"] for fixture in corpus["fixtures"]}
    attempts: set[tuple[int, ...]] = set()
    metadata = None
    phrase = None
    for record in records:
        validate_record(registry, record)
        validate_fixture(record, corpus, fixtures)
        if not applies(interval, record):
            raise ValueError("inapplicable interval")
        identity = tuple(record[key] for key in block["attempt_identity"])
        if identity in attempts:
            raise ValueError("duplicate attempt")
        attempts.add(identity)
        phrase = wake_phrase_group(block["wake_phrase"], interval, record, fixtures)
        current = (*block_metadata(block, record), phrase)
        if metadata is not None and current != metadata:
            raise ValueError("incompatible block")
        metadata = current
    return phrase


def derive_row(
    registry: JsonObject, name: str, records: list[JsonObject], *, corpus: JsonObject
) -> JsonObject:
    """Count planned attempts while summarizing only confirmed intervals."""
    interval = registry["intervals"][name]
    clock = interval_clock(registry, interval)
    phrase = validate_block(registry, interval, records, corpus)
    counts = dict.fromkeys(registry["outcomes"], 0)
    values = []
    for record in records:
        counts[record["outcome"]] += 1
        if not observed_reply_applies(interval, record):
            continue
        elapsed = duration(record, interval, clock)
        if elapsed is not None:
            values.append(elapsed)
    return {
        "interval": name,
        **(
            {registry["aggregation"]["wake_phrase"]["environment_field"]: phrase}
            if phrase is not None
            else {}
        ),
        "attempted": len(records),
        "valid": len(values),
        "missing": len(records) - len(values),
        "failures": sum(counts[outcome] for outcome in registry["failure_outcomes"]),
        "outcomes": counts,
        **duration_summary(registry, values),
    }
