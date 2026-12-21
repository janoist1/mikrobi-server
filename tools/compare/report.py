"""Score independent clock domains, preserving completed spans even on failed turns."""

from collections import Counter, defaultdict

from tests.pr_001 import validator as metrics
from tests.pr_001.validator import JsonObject
from tools.compare.join import CORPUS, REGISTRY, Joined

STATS = [f"{name}_us" for name in REGISTRY["interval_statistics"]]
BUILD_FIELDS = {"server_revision", "firmware_revision", "build_profile", "slot_role"}


def _context(turns: list[JsonObject]) -> JsonObject:
    """Encode categorical metadata by zero-based position in the pinned allowlist."""
    fields = REGISTRY["privacy"]["record"]["fields"]["environment"]["fields"]
    _, fixed = metrics.block_metadata(REGISTRY["aggregation"], turns[0])
    environment = {}
    for key, value in fixed.items():
        choices = fields[key].get("values")
        environment[key] = value if choices is None else choices.index(value)
    fixtures = sorted(turn["environment"]["fixture_id"] for turn in turns)
    return {"environment": environment, "fixtures": fixtures}


def _reference(block: JsonObject, candidates: list[JsonObject]) -> JsonObject:
    """Compare like scenarios across builds. Refuse to pick among multiple baselines."""
    matches = []
    for other in candidates:
        if other["fixtures"] != block["fixtures"]:
            continue
        if all(
            other["environment"][k] == v
            for k, v in block["environment"].items()
            if k not in BUILD_FIELDS
        ):
            matches.append(other["intervals"])
    return matches[0] if len(matches) == 1 else {}


def _delta(current: JsonObject, baseline: JsonObject) -> JsonObject:
    delta: JsonObject = {}
    for stat in STATS:
        now, before = current[stat], baseline.get(stat)
        if before is not None and (
            type(before) not in (int, float)
            or not 0 <= before <= REGISTRY["field_types"]["duration_us"]["maximum"]
        ):
            raise ValueError("invalid baseline duration")
        delta[stat] = None if now is None or before is None else now - before
    return delta


def _score(name: str, turns: list[JsonObject], clock: str, reference: JsonObject) -> JsonObject:
    interval = REGISTRY["intervals"][name]
    observations = []
    failed_observed = 0
    for turn in turns:
        if clock not in turn["markers"]:
            # An absent source cannot supply either required endpoint.
            missing = {interval["start"]: None, interval["end"]: None}
            turn = turn | {"markers": turn["markers"] | {clock: missing}}
        observations.append(turn)
        if turn["outcome"] in REGISTRY["failure_outcomes"]:
            failed_observed += metrics.duration(turn, interval, clock) is not None
    score = metrics.derive_row(REGISTRY, name, observations, corpus=CORPUS)
    valid = score["valid"] - failed_observed
    missing = score["missing"] - (score["failures"] - failed_observed)
    assert score["attempted"] == valid + missing + score["failures"]
    return {
        "attempts": score["attempted"],
        "valid": valid,
        "missing": missing,
        "failed": score["failures"],
        "observed": score["valid"],
        "outcomes": score["outcomes"],
        **{key: score[key] for key in STATS},
        "delta": _delta(score, reference),
    }


def _intervals(
    turns: list[JsonObject],
    requested: list[str] | None,
    reference: JsonObject,
    declared: set[frozenset[str]],
) -> JsonObject:
    result = {}
    for name in requested or REGISTRY["intervals"]:
        interval = REGISTRY["intervals"][name]
        clock = metrics.interval_clock(REGISTRY, interval)
        if not metrics.applies(interval, turns[0]):
            continue
        if requested is None:
            present = [turn["markers"][clock].keys() for turn in turns if clock in turn["markers"]]
            endpoints = {interval["start"], interval["end"]}
            if not any(endpoints <= names for names in present or declared):
                continue
        result[name] = _score(name, turns, clock, reference.get(name, {}))
    return result


def report(
    joined: Joined, intervals: list[str] | None = None, baseline: JsonObject | None = None
) -> JsonObject:
    """Require one joined attempt per identity. Never pool blocks or borrow endpoints.

    Every eligible attempt contributes to exactly one of valid, missing, failed.
    PR-001 observed durations include completed spans from all three categories.
    Only subtract comparable, observed summaries for a unique matched block.
    """
    revision = REGISTRY["revision"] + "/" + CORPUS["revision"]
    if baseline is not None and baseline.get(revision) != 1:
        raise ValueError("incompatible reference")
    references = {} if baseline is None else baseline["blocks"]
    groups: dict[tuple[str, int], list[JsonObject]] = defaultdict(list)
    for turn in joined.turns:
        label = "/".join(turn[k] for k in ("cohort", "origin", "reply_class"))
        groups[label, turn["environment"]["block"]].append(turn)
    blocks: JsonObject = {}
    for (label, _), turns in sorted(groups.items()):
        block = _context(turns)
        metadata = metrics.block_metadata(REGISTRY["aggregation"], turns[0])
        if any(metrics.block_metadata(REGISTRY["aggregation"], t) != metadata for t in turns):
            raise ValueError("incompatible block")
        reference = _reference(block, references.get(label, []))
        block["intervals"] = _intervals(turns, intervals, reference, joined.declared)
        totals = Counter(t["outcome"] for t in turns)
        block["outcomes"] = {name: totals[name] for name in REGISTRY["outcomes"]}
        blocks.setdefault(label, []).append(block)
    return {"join": joined.counts, "blocks": blocks, revision: 1}
