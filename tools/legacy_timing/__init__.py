"""Offline replay of prefiltered, single-client server observations."""

from pathlib import Path
from typing import Any

from tools.metrics.contract import load_registry, validate_cancel_dispatch

type Record = dict[str, Any]
type Readings = dict[str, int | None]


_PATH = Path(__file__).resolve().parents[2] / "contracts/metrics/metrics.v1.json"
_SPEC: Record = load_registry(_PATH)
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


def _observation(raw: object) -> tuple[int, str, str | None, int, dict[str, int]]:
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
    return owner, name, event, elapsed, counters


def _applicable_marks(groups: object) -> Readings:
    """The abort group includes all provider cancellations and worker return."""
    if not isinstance(groups, list):
        raise ValueError("invalid exclusions")
    excluded: set[str] = set()
    for group in groups:
        if (
            type(group) is not str
            or group in excluded
            or group not in {"abort", "asr", "model", "tts", "tool"}
        ):
            raise ValueError("invalid exclusion")
        excluded.add(group)
    marks: Readings = {}
    for key in _EVENTS:
        if "abort" in excluded and (
            key.startswith("server_abort_")
            or "_cancel_" in key
            or key == "server_workers_reclaimed"
        ):
            continue
        if any(key.startswith(f"server_{provider}_cancel_") for provider in excluded):
            continue
        marks[key] = None
    return marks


def _clear_reversed(marks: Readings) -> int:
    """Count all reversed intervals before clearing shared boundaries."""
    pairs = []
    for interval in _SPEC["intervals"].values():
        start, end = interval["start"], interval["end"]
        left, right = marks.get(start), marks.get(end)
        if left is not None and right is not None and right < left:
            pairs.append((start, end))
    for start, end in pairs:
        marks[start] = marks[end] = None
    return len(pairs)


def _keep_repeat(
    name: str,
    event: str,
    seen: dict[str, str],
    load: bool,
    counters: Readings,
    values: dict[str, int],
) -> bool:
    if event.startswith("server_first_"):
        return False
    if name == seen[event] == "eot" and "server_asr_final" not in seen:
        return True
    if event == "server_loop_sampled" and not load:
        peak = counters["event_loop_lag_us"]
        lag = values.get("event_loop_lag_us")
        return lag is not None and (peak is None or lag > peak)
    raise ValueError("repeated event")


def _replay(record: Record, observations: list[object], closed: set[int], groups: object) -> int:
    marks = _applicable_marks(groups)
    counters: Readings = dict.fromkeys(_COUNTERS)
    load = (
        record["cohort"] in {"mixed_load", "isolated_load"}
        or record["environment"]["load"] == "mixed"
    )
    seen: dict[str, str] = {}
    last = last_eot = 0
    valid_clock = True
    for raw in observations:
        owner, name, event, elapsed, values = _observation(raw)
        if owner in closed:
            continue
        if owner != record["attempt"]:
            raise ValueError("unknown attempt")
        if name == "speech_end":
            continue
        # Azure can deliver the earlier decision alongside a later ASR final.
        if elapsed < (last_eot if name == "eot" else last):
            valid_clock = False
        if name == "eot":
            last_eot = elapsed
        last = max(last, elapsed)
        if event is None:
            continue
        if event not in marks:
            raise ValueError("inapplicable observation")
        if event in seen and not _keep_repeat(name, event, seen, load, counters, values):
            continue
        seen[event] = name
        if valid_clock:
            marks[event] = _integer(elapsed + 1, _TYPES[_FIELDS["markers"]["values_ref"]])
            counters.update(values)
    record["markers"] = {"server": marks}
    record["counters"] = counters
    reversed_pairs = _clear_reversed(marks)
    try:
        validate_cancel_dispatch(_SPEC, record)
    except ValueError:
        # Without every provider dispatch the legacy aggregate proves nothing.
        marks[_SPEC["cancel_dispatch"]["aggregate_event"]] = None
    return reversed_pairs


def import_turns(data: object) -> list[Record]:
    """Return the records alone for callers that do not need the run count."""
    return import_run(data)[0]


def import_run(data: object) -> tuple[list[Record], int]:
    """Return detached records and the number of reversed intervals, or reject.

    Pre: one run, increasing ordinals, fresh attempt aliases. Each callback
    carries its original attempt and whole microseconds from that attempt's
    monotonic origin. The caller has selected one reply stream per attempt.

    Invariant: only the current attempt can set its applicable markers.
    Validate late callbacks before discarding them. Only server_first_* keeps
    the first reading. Legacy eot may be revised until ASR final. A discarded
    speech_end and a backdated eot cannot rewind the observation clock.
    Ordinary loop summaries retain the peak. Matched load requires one record
    per sample. Reject other repeated events and contradictory exclusions.

    Post: preserve all attempts, omitting declared inapplicable groups.
    Unobserved marks, both ends of a reversed interval and a cancel aggregate
    without matching provider dispatches are null. A real
    clock reversal invalidates the suffix. Only socket return establishes send.
    """
    if not isinstance(data, list) or not data:
        raise ValueError("expected attempts")
    reversed_pairs = 0
    closed: set[int] = set()
    records: list[Record] = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("observations"), list):
            raise ValueError("missing observations")
        metadata = item.copy()
        observations = metadata.pop("observations")
        groups = metadata.pop("inapplicable", [])
        record = _metadata(metadata, _METADATA)
        if record["attempt"] in closed or (
            records
            and (record["run"] != records[0]["run"] or record["ordinal"] <= records[-1]["ordinal"])
        ):
            raise ValueError("ambiguous turn")
        conditions = _SPEC["cohort_environment"].get(record["cohort"], {})
        if any(record["environment"][key] != value for key, value in conditions.items()):
            raise ValueError("inconsistent cohort")
        reversed_pairs += _replay(record, observations, closed, groups)
        closed.add(record["attempt"])
        records.append(record)
    return records, reversed_pairs
