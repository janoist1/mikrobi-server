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
type BlockKey = tuple[str, int]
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


def _gate_evidence(
    joined: Joined, interval: JsonObject, turns: list[JsonObject], unplanned: int
) -> JsonObject:
    """Count gaps independently of the PR-001 statistical denominator."""
    excluded = 0
    if "planned_reply_class" in interval:
        excluded = unplanned - sum("planned_reply_class" not in t for t in turns)
    else:
        unplanned = 0
    readings = []
    if interval["scorecard_row"] == "audible_answer" and interval["gate"]:
        readings = [joined.clipping_for(t) for t in turns]
    limits = interval["gate"] or {}
    # A record left out of the join may hold a failure of any block, so it counts for all of them.
    gaps = [joined.counts[clock] for clock in ("server", "recorder")]
    supplied = [gap for gap in gaps if gap["paired"] or gap["unpaired_records"]]
    absent = interval["scorecard_row"] == "audible_answer" and gaps[0] not in supplied
    return {
        "unjoined_records": sum(gap["unpaired_records"] for gap in supplied),
        "unjoined_attempts": sum(gap["unpaired_attempts"] for gap in supplied),
        "absent_server": int(absent),
        "unplanned_attempts": unplanned,
        "unplanned_exclusions": excluded,
        "unknown_clipping": sum(None in values for values in readings),
        "clipped_attempts": sum(any(values) for values in readings),
        "unresolved_limits": sum(
            "lte_us" not in rule and "lt_us" not in rule for rule in limits.values()
        ),
    }


def _gate_pass(interval: JsonObject, row: JsonObject) -> int | None:
    """Only complete block evidence can establish a pass. Never infer a missing plan."""
    limits = interval["gate"]
    if not limits or row["attempts"] < row["minimum_attempts"]:
        return None
    if (
        row["unjoined_records"]
        or row["unjoined_attempts"]
        or row["absent_server"]
        or row["unplanned_attempts"]
        or row["unknown_clipping"]
        or row["unresolved_limits"]
        or row["missing"]
    ):
        return None
    if row["failed"] or row["clipped_attempts"]:
        return 0
    if interval["scorecard_row"] == "audible_answer" and row["outcomes"]["ok"] != row["attempts"]:
        return 0
    for stat, rule in limits.items():
        value = row[f"{stat}_us"]
        if "lte_us" in rule and value > rule["lte_us"]:
            return 0
        if "lt_us" in rule and value >= rule["lt_us"]:
            return 0
    return 1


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
        return row | {"scope": BLOCK_SCOPE}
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


def _check_blocks(joined: Joined) -> Counter[BlockKey]:
    """Check settings in device input order and count missing plans before filtering."""
    settings: dict[BlockKey, tuple[list[object], JsonObject]] = {}
    unplanned: Counter[BlockKey] = Counter()
    for turn in joined.turns:
        key = ("/".join((turn["cohort"], turn["origin"])), turn["environment"]["block"])
        metadata = metrics.block_metadata(REGISTRY["aggregation"], turn)
        if settings.setdefault(key, metadata) != metadata:
            raise RecordError(3, "device", joined.index(turn, "device"), "incompatible block")
        if "planned_reply_class" not in turn:
            unplanned[key] += 1
    return unplanned


def _pooled(
    joined: Joined, pools: Pools, explicit: bool, unplanned: Counter[BlockKey]
) -> JsonObject:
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
            row = _score(name, records, completed, None)
            row.update(_gate_evidence(joined, interval, turns, unplanned[label, block_id]))
            row["gate_pass"] = _gate_pass(interval, row)
            rows[name] = row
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
    unplanned = _check_blocks(joined)
    blocks: JsonObject = {}
    pools: Pools = defaultdict(lambda: defaultdict(list))
    for (label, *_), turns in sorted(_groups(joined).items()):
        block = _context(turns[0])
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
    pooled = _pooled(joined, pools, intervals is not None, unplanned)
    return {
        "join": joined.counts,
        "blocks": blocks,
        "pooled": pooled,
        "skipped": skipped,
        revision: 1,
    }
