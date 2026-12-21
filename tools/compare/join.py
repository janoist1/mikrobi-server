"""One device record owns each attempt. A peer can contribute one whole clock or none."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from tests.pr_001.validator import JsonObject, load_object, validate_record

ROOT = Path(__file__).resolve().parents[2] / "contracts/metrics"
REGISTRY = load_object(ROOT / "metrics.v1.json")
CORPUS = load_object(ROOT / "corpus.v1.json")
IDENTITY = REGISTRY["aggregation"]["attempt_identity"]
MEDIA = ("session", "turn", "stream", "sequence", "samples")
type Key = tuple[int, ...]


@dataclass(frozen=True)
class Joined:
    turns: list[JsonObject]
    counts: JsonObject
    declared: set[frozenset[str]]


def _validate(record: JsonObject, clock: str) -> None:
    validate_record(REGISTRY, record)
    if record["markers"].keys() != {clock}:
        raise ValueError("expected one source clock")
    if clock != "server" and "server_capture_samples" in record:
        raise ValueError("unexpected projection")
    env = record["environment"]
    if env["corpus_revision"] != CORPUS["revision"]:
        raise ValueError("incompatible corpus")
    if env["fixture_id"] in CORPUS["tool_fixture_ids"] and record["reply_class"] != "tool":
        raise ValueError("incompatible tool fixture")


def _identity(record: JsonObject) -> Key:
    return tuple(record[k] for k in IDENTITY)


def _turn(record: JsonObject, legacy: bool) -> Key | None:
    if legacy:
        return record["run"], record["ordinal"]
    if "session" in record and "turn" in record:
        return record["run"], record["session"], record["turn"]
    return None


class _Index:
    """Uniqueness is checked before matching, even for contradictory stream IDs."""

    def __init__(self, rows: list[JsonObject], clock: str, legacy: bool):
        self.by_key: dict[Key, JsonObject] = {}
        self.attempts: Counter[Key] = Counter()
        self.turns: Counter[Key | None] = Counter()
        for row in rows:
            _validate(row, clock)
            identity = _identity(row)
            turn = _turn(row, legacy)
            self.attempts[identity] += 1
            self.turns[turn] += 1
            key = turn if legacy and clock != "device" and turn is not None else identity
            if clock == "device" and key in self.by_key:
                previous = self.by_key[key]
                if any(
                    previous[k] != row[k]
                    for k in ("environment", "origin", "cohort", "reply_class", "outcome")
                ):
                    raise ValueError("conflicting device attempt")
            self.by_key[key] = row

    def ambiguous(self, row: JsonObject, turn: Key | None) -> bool:
        return self.attempts[_identity(row)] > 1 or (turn is not None and self.turns[turn] > 1)


def _compatible(device: JsonObject, peer: JsonObject, legacy: bool) -> bool:
    if any(device[k] != peer[k] for k in ("environment", "origin", "cohort", "reply_class")):
        return False
    if legacy:
        return all(device[k] == peer[k] for k in MEDIA if k in device and k in peer)
    return all(k in device and device[k] == peer.get(k) for k in MEDIA)


def _attach(turn: JsonObject, peer: JsonObject) -> None:
    turn["markers"].update(peer["markers"])
    if "server_capture_samples" in peer:
        turn["server_capture_samples"] = peer["server_capture_samples"]
    # A clock may report failure before the other observers have seen it.
    if turn["outcome"] == "ok" or (
        peer["outcome"] in REGISTRY["failure_outcomes"]
        and turn["outcome"] not in REGISTRY["failure_outcomes"]
    ):
        turn["outcome"] = peer["outcome"]


def _pair(
    devices: _Index, turns: list[JsonObject], rows: list[JsonObject], clock: str, legacy: bool
) -> JsonObject:
    peers = _Index(rows, clock, legacy)
    paired = ambiguous = mismatched = 0
    for device in turns:
        turn = _turn(device, legacy)
        if devices.ambiguous(device, turn):
            ambiguous += 1
            continue
        peer = peers.by_key.get(turn if legacy and turn is not None else _identity(device))
        if peer is None:
            continue
        if peers.ambiguous(peer, _turn(peer, legacy)):
            ambiguous += 1
        elif _compatible(device, peer, legacy):
            _attach(device, peer)
            paired += 1
        else:
            mismatched += 1
    assert paired <= min(len(rows), len(turns))
    return dict(
        paired=paired,
        ambiguous=ambiguous,
        mismatched=mismatched,
        unpaired_attempts=len(turns) - paired,
        unpaired_records=len(rows) - paired,
    )


def join(
    devices: list[JsonObject],
    servers: list[JsonObject],
    acoustic: list[JsonObject],
    *,
    legacy: bool = False,
) -> Joined:
    """Require allowlisted, single-clock records. Never consume a source row twice.

    Only unique attempts and unique turns with identical correlation data may pair.
    Legacy single-client turns use run and ordinal. Preserve the device denominator
    and leave every rejected peer clock unavailable. Count unused rows on both sides.
    """
    index = _Index(devices, "device", legacy)
    turns = []
    for identity, device in index.by_key.items():
        markers = dict(device["markers"]) if index.attempts[identity] == 1 else {}
        turns.append(device | {"markers": markers})
    counts: JsonObject = {"attempts": len(turns), "duplicate_devices": len(devices) - len(turns)}
    counts["server"] = _pair(index, turns, servers, "server", legacy)
    counts["recorder"] = _pair(index, turns, acoustic, "recorder", legacy)
    # Record declared endpoint pairs even if every peer was rejected. No offsets
    # from those peers may enter the score.
    declared = {
        frozenset(marks)
        for source in (devices, servers, acoustic)
        for row in source
        for marks in row["markers"].values()
    }
    return Joined(turns, counts, declared)
