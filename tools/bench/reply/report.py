"""PR-002 reports per candidate, plus what metrics-v1.0 has no name for.

Turns with a direct answer never enter the ordinary or the tool report. The
first candidate is the baseline of the others. Offline durations are sums of
injected delays and real waits in our own code. They say nothing about a
provider.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from statistics import median

from mikrobi.media.endpoint.hungarian import Kind
from tools.bench.reply.config import Candidate
from tools.bench.reply.turn import Observed
from tools.compare.join import CORPUS, REGISTRY, join
from tools.compare.report import STATS, report
from tools.metrics.contract import JsonObject, duration_summary, load_object

PATHS = ("ordinary", "tool", "fast_path", "cold")
EXAMPLE = Path(__file__).resolve().parents[3] / "contracts/metrics/examples/wake.json"
# Not in metrics-v1.0, so they stay out of the PR-002 records.
SPANS = (
    "vad_end_to_partial",
    "last_text_to_stream_end",
    "dispatch_to_tool_proposal",
    "last_voice_to_socket_write",
)
# Model spans of requests with and without an action. The other spans apply to all turns.
ONLY = {"last_text_to_stream_end": False, "dispatch_to_tool_proposal": True}
# What a live run measures. Every other row comes from injected delays and doubles.
MEASURED = {
    "asr_final_to_dispatch",
    "dispatch_to_model_text",
    "model_text_to_segment",
    "last_text_to_stream_end",
    "dispatch_to_tool_proposal",
}
FIELDS = ("attempts", "valid_not_failed", "missing", "failed", *STATS)


def _record(seen: Observed, number: int, alias: int, live: bool) -> JsonObject:
    """Correlation and environment of one attempt. The device has no clock here."""
    row: JsonObject = load_object(EXAMPLE)["record"]
    request = seen.attempt.request
    row["environment"].pop("wake_phrase_id")
    row["environment"].update(
        fixture_id=request.fixture,
        corpus_revision=CORPUS["revision"],
        server_revision=alias,
        model_manifest_revision=alias,
        provider_class="mixed" if live else "double",
        link_cohort="sim",
        route_class="offline",
    )
    row.update(
        run=seen.attempt.seed,
        attempt=number,
        ordinal=number,
        turn=number,
        origin="voice",
        cohort="cold" if seen.path == "cold" else "tool" if request.tool else "warm",
        outcome=seen.outcome,
        planned_reply_class="tool" if request.tool else "non_tool",
        reply_class=seen.reply_class,
        phase=_phase(seen),
        counters={},
    )
    return row


def _phase(seen: Observed) -> str:
    """The last phase that an attempt reached."""
    marks = seen.trace["markers"]["server"]
    if marks.get("server_first_opus"):
        return "send"
    return "tts" if marks.get("server_synthesis_requested") else "model"


def records(
    observed: Sequence[Observed], alias: int, live: bool
) -> tuple[list[JsonObject], list[JsonObject]]:
    """Input arrays for tools.compare: every attempt for the device, its trace for the server."""
    devices, servers = [], []
    for number, seen in enumerate(observed, 1):
        base = _record(seen, number, alias, live)
        devices.append(base | {"markers": {"device": {}}})
        servers.append(base | seen.trace)
    return devices, servers


def _spans(seen: Observed) -> dict[str, int | None]:
    marks = seen.trace["markers"]["server"]
    voice, write = marks.get("server_last_voiced_sample"), marks.get("server_socket_write")
    return {
        "vad_end_to_partial": seen.partial_us,
        "last_text_to_stream_end": seen.stream_end_us,
        "dispatch_to_tool_proposal": seen.proposal_us,
        "last_voice_to_socket_write": None if voice is None or write is None else write - voice,
    }


def _span_rows(observed: Sequence[Observed]) -> JsonObject:
    """Same disjoint counts and statistics as PR-002."""
    rows: JsonObject = {}
    failures = REGISTRY["failure_outcomes"]
    for name in SPANS:
        readings = [
            (_spans(seen)[name], seen.outcome in failures)
            for seen in observed
            if name not in ONLY
            or (seen.path != "fast_path" and seen.attempt.request.tool is ONLY[name])
        ]
        if not readings:
            continue
        values = [value for value, _ in readings if value is not None]
        failed = sum(bad for _, bad in readings)
        valid = sum(value is not None and not bad for value, bad in readings)
        rows[name] = {
            "attempts": len(readings),
            "valid_not_failed": valid,
            "missing": len(readings) - valid - failed,
            "failed": failed,
            "observed": len(values),
            **duration_summary(REGISTRY, values),
        }
    return rows


def source(stage: str, path: str, live: bool) -> str:
    if not live or path == "fast_path":
        return "injected"
    if stage == "last_voice_to_socket_write":
        return "mixed"
    return "measured" if stage in MEASURED else "injected"


def _stages(body: JsonObject) -> list[tuple[str, str, JsonObject]]:
    """Every pooled row with its cohort and origin."""
    return [
        (name, stage, row)
        for name, groups in body["pooled"].items()
        for group in groups
        for stage, row in group["intervals"].items()
    ]


def _quality(observed: Sequence[Observed], planned: int, without_usage: bool) -> JsonObject:
    slow = [seen for seen in observed if seen.attempt.request.cohort == "hesitation"]
    first = [seen.first_characters for seen in observed if seen.first_characters is not None]
    counts: JsonObject = {
        "planned": planned,
        "attempts": len(observed),
        "failed": sum(seen.outcome != "ok" for seen in observed),
        "split": sum(seen.upload.split for seen in observed),
        "hesitation_attempts": len(slow),
        "hesitation_split": sum(seen.upload.split for seen in slow),
        "without_usage": int(without_usage),
        "wrong": sum(not seen.correct for seen in observed),
        # Only these can react to quick_ms.
        "quick_commands": sum(seen.upload.endpoint.kind is Kind.QUICK for seen in observed),
        "endpoint_waited_for_partial": sum(seen.upload.by_partial for seen in observed),
        "first_segment_characters_median": median(first) if first else None,
    }
    clean = not any(counts[key] for key in ("failed", "split", "wrong", "without_usage"))
    return counts | {"qualified": int(bool(observed) and clean and len(observed) == planned)}


def _fast_path(observed: Sequence[Observed]) -> JsonObject:
    eligible = [seen for seen in observed if seen.attempt.request.fast]
    direct = [seen for seen in observed if seen.path == "fast_path"]
    hits = sum(seen.attempt.request.fast for seen in direct)
    return {
        "attempts": len(observed),
        "eligible": len(eligible),
        "hits": hits,
        "missed": len(eligible) - hits,
        "false_hits": len(direct) - hits,
        "coverage_percent": 100 * hits / len(eligible) if eligible else None,
    }


def _usage(observed: Sequence[Observed], units: int) -> JsonObject:
    """Units are what the gateway booked, with the full reserve for an uncertain attempt.

    Each opened session adds one unit for its admission.
    """
    sent = [s for s in observed if s.trace["markers"]["server"].get("server_reply_dispatched")]
    return {
        "model_requests": len(sent),
        "model_units": units,
        "synthesis_characters": sum(seen.characters for seen in observed),
    }


def summarize(
    candidate: Candidate,
    observed: Sequence[Observed],
    *,
    alias: int,
    planned: int,
    units: int,
    reference: Candidate,
    baseline: JsonObject | None,
    live: bool = False,
    without_usage: bool = False,
) -> JsonObject:
    """One candidate. baseline is the summary of the reference, or None for itself.

    Post: every turn is in reports or, if PR-002 refuses its path, in rejected as a record.
    """
    reports: JsonObject = {}
    spans: JsonObject = {}
    sources: JsonObject = {}
    rejected: JsonObject = {}
    for path in PATHS:
        chosen = [seen for seen in observed if seen.path == path]
        if chosen:
            devices, servers = records(chosen, alias, live)
            before = None if baseline is None else baseline["reports"].get(path)
            spans[path] = _span_rows(chosen)
            stages = [*spans[path]]
            try:
                reports[path] = report(join(devices, servers, []), None, before)
                stages += [stage for _, stage, _ in _stages(reports[path])]
            except Exception as error:  # The turns may have been paid for, so never lose them.
                rejected[path] = {"error": str(error), "server": servers}
            sources[path] = {stage: source(stage, path, live) for stage in stages}
    return {
        "changed": candidate.changed(reference),
        "reports": reports,
        "bench_spans": spans,
        "sources": sources,
        "rejected": rejected,
        "quality": _quality(observed, planned, without_usage),
        "fast_path": _fast_path(observed),
        "usage": _usage(observed, units),
    }


def _table(headers: Sequence[str], rows: list[list[object]]) -> list[str]:
    lines = ["|".join(headers), "|".join(["---"] * len(headers))]
    return lines + ["|".join("null" if v is None else str(v) for v in row) for row in rows]


def markdown(result: JsonObject) -> str:
    """What the run was, pooled PR-002 rows and bench spans, then the counts and any rejected
    records. JSON has the fixture rows."""
    stages: list[list[object]] = []
    counts: list[list[object]] = []
    for name, summary in result["candidates"].items():
        for path, spans in summary["bench_spans"].items():
            rows = _stages(summary["reports"].get(path, {"pooled": {}}))
            for group, stage, row in [*rows, *(("bench", *span) for span in spans.items())]:
                origin = summary["sources"][path][stage]
                stages.append([name, path, group, stage, origin, *(row[f] for f in FIELDS)])
        for section in ("quality", "fast_path", "usage"):
            counts += [[name, section, key, value] for key, value in summary[section].items()]
    return "\n".join(
        [
            *_table(["run", "value"], [[k, v] for k, v in result.items() if k != "candidates"]),
            "",
            *_table(["candidate", "path", "group", "stage", "source", *FIELDS], stages),
            "",
            *_table(["candidate", "section", "count", "value"], counts),
            *(
                f"\nrejected {name}: {json.dumps(summary['rejected'])}"
                for name, summary in result["candidates"].items()
                if summary["rejected"]
            ),
        ]
    )
