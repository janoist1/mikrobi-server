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


def _score(
    name: str, turns: list[JsonObject], failed_observed: int, reference: JsonObject
) -> JsonObject:
    score = metrics.derive_row(REGISTRY, name, turns, corpus=CORPUS)
    valid = score["valid"] - failed_observed
    missing = score["missing"] - (score["failures"] - failed_observed)
    assert score["attempted"] == valid + missing + score["failures"]
    # MIGRATION measurement contract specifies attempts for voice, cancels and resets.
    minimum = (
        10 if turns[0]["cohort"] in {"abort", "boot_known_network", "boot_unreachable"} else 20
    )
    return {
        "attempts": score["attempted"],
        "valid_not_failed": valid,
        "missing": missing,
        "failed": score["failures"],
        "observed": score["valid"],
        "outcomes": score["outcomes"],
        **{key: score[key] for key in [*STATS, PHRASE] if key in score},
        "minimum_attempts": minimum,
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


def report(
    joined: Joined, intervals: list[str] | None = None, baseline: JsonObject | None = None
) -> JsonObject:
    """Require one joined attempt per identity. Never pool fixtures or borrow endpoints.

    Every eligible attempt contributes to one of valid_not_failed, missing, failed.
    Completed failures contribute to the observed distribution. Only compare unique
    matched baselines when both attempt counts reach the measurement minimum.
    """
    revision = REGISTRY["revision"] + "/" + CORPUS["revision"]
    if baseline is not None and baseline.get(revision) != 1:
        raise ValueError("incompatible reference")
    references = {} if baseline is None else baseline["blocks"]
    blocks: JsonObject = {}
    for (label, *_), turns in sorted(_groups(joined).items()):
        block = _context(turns[0])
        metadata = metrics.block_metadata(REGISTRY["aggregation"], turns[0])
        for turn in turns:
            if metrics.block_metadata(REGISTRY["aggregation"], turn) != metadata:
                raise RecordError(3, "device", joined.index(turn, "device"), "incompatible block")
        reference, diagnostics = _reference(label, block, references)
        block.update(_intervals(joined, turns, intervals, reference, diagnostics))
        totals = Counter(t["outcome"] for t in turns)
        block["outcomes"] = {name: totals[name] for name in REGISTRY["outcomes"]}
        blocks.setdefault(label, []).append(block)
    skipped = {} if blocks else dict.fromkeys(intervals or [], 2)
    return {"join": joined.counts, "blocks": blocks, "skipped": skipped, revision: 1}
