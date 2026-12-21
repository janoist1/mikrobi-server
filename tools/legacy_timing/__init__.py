"""Offline replay of prefiltered, single-client server observations."""

import json
from pathlib import Path
from typing import Any

type Record = dict[str, Any]


_PATH = Path(__file__).resolve().parents[2] / "contracts/metrics/metrics.v1.json"
_SPEC: Record = json.loads(_PATH.read_text(encoding="utf-8"))
_FIELDS = _SPEC["privacy"]["record"]["fields"]
_TYPES = _SPEC["field_types"]
_EVENTS = {
    key: spec
    for key, spec in _SPEC[_FIELDS["markers"]["keys_from"]].items()
    if spec["clock"] == "server"
}
_COUNTERS = sorted({key for spec in _EVENTS.values() for key in spec.get("counters", [])})
_METADATA = {
    key: spec
    for key, spec in _FIELDS.items()
    if key == "environment" or "ref" in spec or spec.get("type") == "enum"
}
# Only aliases with matching boundaries. The legacy speech_end estimate lacks
# a sample anchor and filler is distinct from ordinary encoded reply media.
_LEGACY = {
    "speech_end": None,
    "filler": None,
    "eot": "server_endpoint_decided",
    "asr_final": "server_asr_final",
    "llm_start": "server_reply_dispatched",
    "llm_first": "server_first_model_text",
    "seg_first": "server_first_speakable_segment",
    "pcm_first": "server_first_synthesis_pcm",
    "opus_first": "server_first_opus",
}


def _integer(value: object, spec: Record) -> int:
    if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
        raise ValueError("invalid measurement")
    return value


def _metadata(value: object, fields: Record) -> Record:
    """Rebuild only the registered metadata. No callback or content passes through."""
    if not isinstance(value, dict) or value.keys() - fields.keys():
        raise ValueError("invalid metadata")
    result: Record = {}
    for key, spec in fields.items():
        if key not in value:
            if spec.get("required"):
                raise ValueError("missing metadata")
            continue
        item = value[key]
        if "ref" in spec:
            result[key] = _integer(item, _TYPES[spec["ref"]])
        elif spec["type"] == "enum":
            choices = _SPEC[spec["values_from"]] if "values_from" in spec else spec["values"]
            if type(item) is not str or item not in choices:
                raise ValueError("invalid classification")
            result[key] = item
        elif spec["type"] == "object":
            result[key] = _metadata(item, spec["fields"])
        else:
            raise ValueError("unsupported metadata")
    return result


def _observation(raw: object) -> tuple[int, str | None, int, dict[str, int]]:
    if not isinstance(raw, dict):
        raise ValueError("invalid callback")
    required = {"attempt", "event", "elapsed_us"}
    if not required <= raw.keys() <= required | {"counters"}:
        raise ValueError("invalid callback fields")
    owner = _integer(raw["attempt"], _TYPES[_FIELDS["attempt"]["ref"]])
    elapsed = _integer(raw["elapsed_us"], _TYPES["duration_us"])
    name = raw["event"]
    if type(name) is not str:
        raise ValueError("invalid event")
    event = _LEGACY.get(name, name)
    if event is not None and (
        event not in _EVENTS or event == _SPEC["server_capture_projection"]["projected_event"]
    ):
        raise ValueError("unsupported event")
    counters = raw.get("counters", {})
    allowed = _EVENTS[event].get("counters", []) if event else []
    if not isinstance(counters, dict) or counters.keys() - set(allowed):
        raise ValueError("invalid counters")
    for key, value in counters.items():
        _integer(value, _TYPES[_FIELDS["counters"]["fields"][key]["ref"]])
    return owner, event, elapsed, counters


def _replay(record: Record, observations: list[object], closed: set[int]) -> None:
    marks: dict[str, int | None] = dict.fromkeys(_EVENTS)
    counters: dict[str, int | None] = dict.fromkeys(_COUNTERS)
    last = 0
    valid_clock = True
    for raw in observations:
        owner, event, elapsed, values = _observation(raw)
        if owner in closed:
            continue
        if owner != record["attempt"]:
            raise ValueError("unknown attempt")
        if elapsed < last:
            valid_clock = False
        last = elapsed
        if valid_clock and event is not None and marks[event] is None:
            marks[event] = _integer(elapsed + 1, _TYPES[_FIELDS["markers"]["values_ref"]])
            counters.update(values)
    for interval in _SPEC["intervals"].values():
        start, end = marks.get(interval["start"]), marks.get(interval["end"])
        if start is not None and end is not None and end < start:
            raise ValueError("reversed stage order")
    record["markers"] = {"server": marks}
    record["counters"] = counters


def import_turns(data: object) -> list[Record]:
    """Return one detached metrics record per attempt, or reject the batch.

    Pre: one run, increasing ordinals, fresh attempt aliases. Each callback
    carries its original attempt and whole microseconds from that attempt's
    monotonic origin. The caller has selected one reply stream per attempt.

    Invariant: only the current attempt can set its first marks and counters.
    Validate even late callbacks, but never let them advance the current clock.
    Once time reverses, no later observation can complete a span in this turn.

    Post: closing a turn freezes its observations. Unknown stages remain null.
    Only a successful socket return establishes send. No implicit clock reads.
    """
    if not isinstance(data, list) or not data:
        raise ValueError("expected attempts")
    closed: set[int] = set()
    records: list[Record] = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("observations"), list):
            raise ValueError("missing observations")
        record = _metadata({k: v for k, v in item.items() if k != "observations"}, _METADATA)
        if record["attempt"] in closed or (
            records
            and (record["run"] != records[0]["run"] or record["ordinal"] <= records[-1]["ordinal"])
        ):
            raise ValueError("ambiguous turn")
        conditions = _SPEC["cohort_environment"].get(record["cohort"], {})
        if any(record["environment"][key] != value for key, value in conditions.items()):
            raise ValueError("inconsistent cohort")
        _replay(record, item["observations"], closed)
        closed.add(record["attempt"])
        records.append(record)
    return records
