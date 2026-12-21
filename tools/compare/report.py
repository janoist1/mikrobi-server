"""Score independent clock domains, preserving completed spans even on failed turns."""

from collections import Counter, defaultdict

from tools.compare.join import CORPUS, FIXTURES, REGISTRY, Joined, RecordError
from tools.metrics import contract as metrics
from tools.metrics.contract import JsonObject

STATS = [f"{name}_us" for name in REGISTRY["interval_statistics"]]
BUILD_FIELDS = {
    "server_revision",
    "firmware_revision",
    "build_profile",
    "slot_role",
    "provider_class",
    "model_manifest_revision",
}
WAKE = REGISTRY["aggregation"]["wake_phrase"]
PHRASE = WAKE["environment_field"]
FIXTURE_SCOPE = 1
BLOCK_SCOPE = 2
type PoolKey = tuple[str, int, int]
type Pools = dict[PoolKey, dict[str, list[JsonObject]]]


def _context(turn: JsonObject) -> JsonObject:
    """Encode categorical metadata by zero-based position in the pinned allowlist."""
    fields = REGISTRY["privacy"]["record"]["fields"]["environment"]["fields"]
    environment = {}
    for key, value in turn["environment"].items():
        choices = fields[key].get("values")
        environment[key] = value if choices is None else choices.index(value)
    if FIXTURES[environment["fixture_id"]] == WAKE["fixture_cohort"]:
        environment.setdefault(PHRASE, environment["fixture_id"])
    return {"environment": environment, "planned": int("planned_reply_class" in turn)}


def _reference(
    label: str, block: JsonObject, references: JsonObject
) -> tuple[JsonObject, JsonObject]:
    """Require one matched fixture and plan. Report distance to the closest candidate."""
    matches = []
    differences = []
    env = block["environment"]
    for other_label, candidates in references.items():
        labels = sum(a != b for a, b in zip(label.split("/"), other_label.split("/"), strict=True))
        for other in candidates:
            previous = other["environment"]
            keys = (env.keys() | previous.keys()) - BUILD_FIELDS
            mismatch = labels + sum(env.get(k) != previous.get(k) for k in keys)
            if label == other_label and block["planned"] != other["planned"]:
                mismatch += 1
            differences.append(mismatch)
            if not mismatch:
                matches.append(other["intervals"])
    diagnostics = {
        "baseline_candidates": len(differences),
        "matching_baselines": len(matches),
        "mismatched_fields": min(differences, default=0),
    }
    return (matches[0] if len(matches) == 1 else {}), diagnostics


def _delta(current: JsonObject, baseline: JsonObject, minimum: int) -> JsonObject:
    delta: JsonObject = {}
    enough = min(current["attempted"], baseline.get("attempts", 0)) >= minimum
    for stat in STATS:
        now, before = current[stat], baseline.get(stat)
        if before is not None and (
            type(before) not in (int, float)
            or not 0 <= before <= REGISTRY["field_types"]["duration_us"]["maximum"]
        ):
            raise ValueError("invalid baseline duration")
        delta[stat] = None if not enough or now is None or before is None else now - before
    return delta


def _observations(
    joined: Joined, turns: list[JsonObject], interval: JsonObject, explicit: bool
) -> tuple[list[JsonObject], int]:
    """Unpaired clocks have no readings. A declared reading requires explicit endpoints."""
    clock = metrics.interval_clock(REGISTRY, interval)
    endpoints = {interval["start"], interval["end"]}
    observations = []
    failed_observed = 0
    for turn in turns:
        marks = turn["markers"].get(clock)
        if marks is None or (not explicit and endpoints.isdisjoint(marks)):
            missing = dict.fromkeys(endpoints)
            turn = turn | {"markers": turn["markers"] | {clock: missing}}
        observations.append(turn)
        if not metrics.observed_reply_applies(interval, turn):
            continue
        try:
            elapsed = metrics.duration(turn, interval, clock)
        except ValueError as exc:
            raise RecordError(4, clock, joined.index(turn, clock), str(exc)) from exc
        if elapsed is not None and turn["outcome"] in REGISTRY["failure_outcomes"]:
            failed_observed += 1
    return observations, failed_observed


def _gate_pass(name: str, row: JsonObject, turns: list[JsonObject]) -> int | None:
    """Decide block timing only. Missing evidence and relative M0 rules stay open."""
    interval = REGISTRY["intervals"][name]
    limits = interval["gate"]
    if not limits or row["attempts"] < row["minimum_attempts"]:
        return None
    if row["failed"]:
        return 0
    if interval["scorecard_row"] == "audible_answer" and any(
        t["outcome"] != "ok" or t.get("counters", {}).get("clipped_prefixes") for t in turns
    ):
        return 0
    if row["missing"]:
        return None
    decision: int | None = 1
    for stat, rule in limits.items():
        value = row[f"{stat}_us"]
        if "lte_us" in rule:
            if value > rule["lte_us"]:
                return 0
        elif "lt_us" in rule:
            if value >= rule["lt_us"]:
                return 0
        else:
            decision = None
    return decision


def _score(
    name: str, turns: list[JsonObject], failed_observed: int, reference: JsonObject | None
) -> JsonObject:
    score = metrics.derive_row(REGISTRY, name, turns, corpus=CORPUS)
    valid = score["valid"] - failed_observed
    missing = score["missing"] - (score["failures"] - failed_observed)
    assert score["attempted"] == valid + missing + score["failures"]
    # MIGRATION measurement contract specifies attempts for voice, cancels and resets.
    minimum = (
        10 if turns[0]["cohort"] in {"abort", "boot_known_network", "boot_unreachable"} else 20
    )
    row: JsonObject = {
        "attempts": score["attempted"],
        "valid_not_failed": valid,
        "missing": missing,
        "failed": score["failures"],
        "observed": score["valid"],
        "outcomes": score["outcomes"],
        **{key: score[key] for key in [*STATS, PHRASE] if key in score},
        "minimum_attempts": minimum,
    }
    if reference is None:
        return row | {"scope": BLOCK_SCOPE, "gate_pass": _gate_pass(name, row, turns)}
    return row | {
        "scope": FIXTURE_SCOPE,
        "gate_pass": None,
        "baseline_attempts": reference.get("attempts", 0),
        "delta": _delta(score, reference, minimum),
    }


def _intervals(
    joined: Joined,
    turns: list[JsonObject],
    requested: list[str] | None,
    reference: JsonObject,
    diagnostics: JsonObject,
) -> JsonObject:
    rows, skipped = {}, {}
    for name in requested or REGISTRY["intervals"]:
        interval = REGISTRY["intervals"][name]
        if not metrics.applies(interval, turns[0]):
            if requested:
                skipped[name] = 1
            continue
        if requested is None and not {interval["start"], interval["end"]} <= joined.declared:
            continue
        records, completed = _observations(joined, turns, interval, requested is not None)
        rows[name] = _score(name, records, completed, reference.get(name, {})) | diagnostics
    return {"intervals": rows, "skipped": skipped}


def _groups(joined: Joined) -> dict[tuple[str, int, int, int, int], list[JsonObject]]:
    groups: dict[tuple[str, int, int, int, int], list[JsonObject]] = defaultdict(list)
    for turn in joined.turns:
        reply = turn.get("planned_reply_class") or turn["reply_class"]
        label = "/".join((turn["cohort"], turn["origin"], reply))
        context = _context(turn)
        env = context["environment"]
        groups[
            label, env["block"], env["fixture_id"], env.get(PHRASE, 0), context["planned"]
        ].append(turn)
    return groups


def _pooled(joined: Joined, pools: Pools, explicit: bool) -> JsonObject:
    """Re-score individual eligible attempts. Each wake phrase owns a separate row."""
    result: JsonObject = {}
    for (label, block_id, phrase), intervals in sorted(pools.items()):
        env = {"block": block_id}
        if phrase:
            env[PHRASE] = phrase
        rows = {}
        for name, turns in intervals.items():
            interval = REGISTRY["intervals"][name]
            records, completed = _observations(joined, turns, interval, explicit)
            rows[name] = _score(name, records, completed, None)
        result.setdefault(label, []).append({"environment": env, "intervals": rows})
    return result


def report(
    joined: Joined, intervals: list[str] | None = None, baseline: JsonObject | None = None
) -> JsonObject:
    """Require one joined attempt per identity. Pool applicable turns only within a block.

    Every eligible attempt contributes to one of valid_not_failed, missing, failed.
    Completed failures contribute to the observed distribution. Only compare unique
    matched baselines when both attempt counts reach the measurement minimum.
    """
    revision = REGISTRY["revision"] + "/" + CORPUS["revision"]
    if baseline is not None and baseline.get(revision) != 1:
        raise ValueError("incompatible reference")
    references = {} if baseline is None else baseline["blocks"]
    blocks: JsonObject = {}
    pools: Pools = defaultdict(lambda: defaultdict(list))
    for (label, *_), turns in sorted(_groups(joined).items()):
        block = _context(turns[0])
        metadata = metrics.block_metadata(REGISTRY["aggregation"], turns[0])
        for turn in turns:
            if metrics.block_metadata(REGISTRY["aggregation"], turn) != metadata:
                raise RecordError(3, "device", joined.index(turn, "device"), "incompatible block")
        reference, diagnostics = _reference(label, block, references)
        block.update(_intervals(joined, turns, intervals, reference, diagnostics))
        for name, row in block["intervals"].items():
            group = label.rsplit("/", 1)[0]
            key = group, block["environment"]["block"], row.get(PHRASE, 0)
            pools[key][name].extend(turns)
        totals = Counter(t["outcome"] for t in turns)
        block["outcomes"] = {name: totals[name] for name in REGISTRY["outcomes"]}
        blocks.setdefault(label, []).append(block)
    skipped = {} if blocks else dict.fromkeys(intervals or [], 2)
    pooled = _pooled(joined, pools, intervals is not None)
    return {
        "join": joined.counts,
        "blocks": blocks,
        "pooled": pooled,
        "skipped": skipped,
        revision: 1,
    }
