"""One device record owns each attempt. A peer can contribute one whole clock or none."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from tools.metrics.contract import (
    JsonObject,
    load_object,
    load_registry,
    validate_fixture,
    validate_record,
)

ROOT = Path(__file__).resolve().parents[2] / "contracts/metrics"
REGISTRY = load_registry(ROOT / "metrics.v1.json")
CORPUS = load_object(ROOT / "corpus.v1.json")
FIXTURES = {fixture["id"]: fixture["cohort"] for fixture in CORPUS["fixtures"]}
CONTEXT = ("environment", "origin", "cohort", "reply_class", "planned_reply_class")
IDENTITY = REGISTRY["aggregation"]["attempt_identity"]
MEDIA = ("session", "turn", "stream", "sequence", "samples")
type Key = tuple[int, ...]


class RecordError(ValueError):
    """Only numeric location and category may cross the CLI boundary."""

    def __init__(self, code: int, clock: str, index: int, message: str):
        super().__init__(message)
        self.diagnostic = {
            "error": code,
            "source": ("device", "server", "recorder").index(clock) + 1,
            "index": index,
        }


@dataclass(frozen=True)
class Joined:
    turns: list[JsonObject]
    counts: JsonObject
    declared: set[str]
    positions: dict[Key, dict[str, int]]
    clipping: dict[Key, list[int | None]]

    def clipping_for(self, turn: JsonObject) -> list[int | None]:
        """One reading per contributing source. Preserve unknowns and never sum peer counts."""
        return self.clipping[_identity(turn)]

    def supplied(self) -> list[str]:
        """Peer clocks with at least one record. The CLI rejects a named file without any."""
        clocks = ("server", "recorder")
        return [c for c in clocks if self.counts[c]["paired"] or self.counts[c]["unpaired_records"]]

    def index(self, turn: JsonObject, clock: str) -> int:
        return self.positions[_identity(turn)].get(clock, 0)


def _validate(record: JsonObject, clock: str) -> None:
    validate_record(REGISTRY, record)
    if record["markers"].keys() != {clock}:
        raise ValueError("expected one source clock")
    if clock != "server" and "server_capture_samples" in record:
        raise ValueError("unexpected projection")
    validate_fixture(record, CORPUS, FIXTURES)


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
        self.indices: dict[Key, int] = {}
        for index, row in enumerate(rows, 1):
            try:
                _validate(row, clock)
            except ValueError as exc:
                raise RecordError(3, clock, index, str(exc)) from exc
            identity = _identity(row)
            turn = _turn(row, legacy)
            self.attempts[identity] += 1
            self.turns[turn] += 1
            key = turn if legacy and clock != "device" and turn is not None else identity
            if clock == "device" and key in self.by_key:
                previous = self.by_key[key]
                if any(previous.get(k) != row.get(k) for k in (*CONTEXT, "outcome")):
                    raise RecordError(3, clock, index, "conflicting device attempt")
            self.indices[key] = index
            self.by_key[key] = row

    def ambiguous(self, row: JsonObject, turn: Key | None) -> bool:
        return self.attempts[_identity(row)] > 1 or (turn is not None and self.turns[turn] > 1)


def _compatible(device: JsonObject, peer: JsonObject, legacy: bool) -> bool:
    if any(device.get(k) != peer.get(k) for k in CONTEXT):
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
    devices: _Index, joined: Joined, rows: list[JsonObject], clock: str, legacy: bool
) -> JsonObject:
    turns = joined.turns
    peers = _Index(rows, clock, legacy)
    paired = ambiguous = mismatched = 0
    for device in turns:
        turn = _turn(device, legacy)
        if devices.ambiguous(device, turn):
            ambiguous += 1
            continue
        key = turn if legacy and turn is not None else _identity(device)
        peer = peers.by_key.get(key)
        if peer is None:
            continue
        if peers.ambiguous(peer, _turn(peer, legacy)):
            ambiguous += 1
        elif _compatible(device, peer, legacy):
            _attach(device, peer)
            joined.clipping_for(device).append(peer.get("counters", {}).get("clipped_prefixes"))
            joined.positions[_identity(device)][clock] = peers.indices[key]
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
    positions = {key: {"device": n} for key, n in index.indices.items()}
    clipping = {
        key: [row.get("counters", {}).get("clipped_prefixes")] for key, row in index.by_key.items()
    }
    joined = Joined(turns, counts, set(), positions, clipping)
    counts["server"] = _pair(index, joined, servers, "server", legacy)
    counts["recorder"] = _pair(index, joined, acoustic, "recorder", legacy)
    # Rejected peers declare names only. Their offsets never enter the score.
    for source in (devices, servers, acoustic):
        for row in source:
            for marks in row["markers"].values():
                joined.declared.update(marks)
    return joined
