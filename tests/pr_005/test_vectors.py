"""Check every published vector with an independent decoder and the reference model."""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.pr_005.model import (
    Do,
    Endpoint,
    Message,
    Outcome,
    Policy,
    Receive,
    Step,
    Stream,
    Turn,
)
from tests.pr_005.roles import Device, Record, Server
from tests.pr_005.wire import admit, check_control, decode_media, parse_text

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts/v1"
PROTOCOL = (ROOT / "docs/PROTOCOL.md").read_text()
LIFECYCLE = (CONTRACT / "lifecycle.md").read_text()
RULES = set(re.findall(r"^- \*\*([A-Z]{3}-\d+) ", LIFECYCLE, re.MULTILINE))
THEMES = {path.stem: json.loads(path.read_text()) for path in CONTRACT.glob("vectors/*.json")}
VECTORS = [(theme["kind"], vector) for theme in THEMES.values() for vector in theme["vectors"]]
TOPICS = set(
    """
    format final-trim empty-stream downgrade-minor unsupported-major principal duplicate
    contradictory-duplicate gap wrap crossed-close crossed-cancel cancelled-writer
    overlap-disabled wrong-route wrong-profile reserved-bits sample-step stream-id stereo
    payload-length silence text-limits non-finite duplicate-members unknown-type
    unnegotiated-type demo-grant revoked-token utf8 resume media-selection
    """.split()
)
SELECTED = ("minor", "up", "down", "max_payload", "caps", "resume_state")
SID = "s1"


def cases(kind: str) -> list[Any]:
    return [pytest.param(vector, id=vector["id"]) for k, vector in VECTORS if k == kind]


class Side:
    """The endpoint under test, set up from a vector's preconditions."""

    def __init__(self, role: str, given: Message) -> None:
        self.role, self.peer = role, "S" if role == "D" else "D"
        self.end: Endpoint = Device() if role == "D" else Server()
        self.max_payload = 512
        self.trimmed = 0
        if given["session"] == "negotiating":
            self._negotiating(given)
            return
        profile, state = given["negotiated"], given.get("state", {})
        self.max_payload = profile["max_payload"]
        self.end._reset(SID, profile["up"], profile["down"], tuple(profile["caps"]))
        self.end.state = "open"
        opened = state.get("opened", {"turn": 0, "up": 0, "down": 0})
        self.end.opened = {"up": opened["up"], "down": opened["down"]}
        self.end.turn = Turn(opened["turn"])
        if turn := state.get("turn"):
            upload = opened["up"] if turn["phase"] == "capture" else 0
            self.end.turn, self.end.active = Turn(turn["id"], turn["phase"], upload), True
        if live := state.get("stream"):
            way = "up" if live["id"] % 2 else "down"
            stream = Stream(live["id"], self.end.frame[way], live["packets"], live["samples"])
            stream.ended = turn["phase"] == "draining"
            self.end.streams[way] = stream

    def _negotiating(self, given: Message) -> None:
        self.end.state = "negotiating"
        if isinstance(self.end, Device):
            self.end.offer = given["offer"]
            return
        assert isinstance(self.end, Server)
        server: Message = {
            name: tuple(value) if isinstance(value, list) else value
            for name, value in given["server"].items()
        }
        self.end.policy, self.end.principal = Policy(**server), given.get("principal", "robot-a")
        self.end.now_ms = 100_000
        for sid, old in given.get("records", {}).items():
            ended = 100_000 - old["age_ms"]
            record = Record(old["principal"], old["last_retired_turn"], ended, ())
            self.end.records[sid] = record

    def _decode(self, raw: bytes, text: bool, sender: str) -> Message:
        if text:
            message = parse_text(raw)
            check_control(message, sender, self.end.sid, self.end.caps)
            return message
        if self.end.state == "negotiating":
            return {"type": "media"}
        way = "up" if sender == "D" else "down"
        rate = {"up": 16, "down": 24}[way]
        return decode_media(raw, way, self.end.frame[way] // rate, self.max_payload)

    def receive(self, raw: bytes, text: bool) -> tuple[Message, str]:
        try:
            message = self._decode(raw, text, self.peer)
        except Outcome as out:
            return {"result": "close", "code": out.code, "close": out.close}, out.rule
        stream = self.end.streams["up" if self.role == "S" else "down"]
        self.trimmed = stream.frame if stream and stream.held else 0
        before = stream.position if stream else 0
        step = self.end.step(Receive(message), 100_000)
        return self._describe(message, step, raw, before), step.rule

    def _describe(self, m: Message, step: Step, raw: bytes, before: int) -> Message:
        match step.verdict:
            case "discard":
                return {"result": "discard"}
            case "fatal":
                return {"result": "close", "code": step.code, "close": step.close}
            case "cancel_turn":
                sent = [e["message"] for e in step.effects if e["effect"] == "send"]
                assert [x["type"] for x in sent] == ["cancel"]
                return {"result": "cancel_turn", "reason": sent[0]["reason"]}
        result: Message = {"result": "accept"}
        if m["type"] == "media":
            fields = {name: m[name] for name in ("stream", "seq", "sample", "final")}
            fields |= {"payload_bytes": len(raw) - 16, "samples": m["samples"]}
            rate = 16 if m["stream"] % 2 else 24
            fields |= {"duration_ms": m["samples"] // rate, "end": m["sample"] + m["samples"]}
            result["media"] = fields
        elif m["type"] in {"listen_close", "media_end"}:
            result["valid_samples"] = m["samples"]
            kept = m["samples"] - before if self.trimmed else 0
            result["trimmed_samples"] = self.trimmed - kept if self.trimmed else 0
        elif m["type"] in {"hello", "hello_ack"}:
            sent = [e["message"] for e in step.effects if e["effect"] == "send"]
            result["selected"] = {name: (sent or [m])[0][name] for name in SELECTED}
            restored = [e["turns"] for e in step.effects if e["effect"] == "context"]
            if restored:
                result["restored_turns"] = [turn for _, turn in restored[0]]
        elif m["type"] == "cancel":
            result["replies"] = [e["message"] for e in step.effects if e["effect"] == "send"]
        return result

    def emit(self, raw: bytes, text: bool) -> None:
        """Replay a local decision and require exactly the message that the vector shows."""
        m = self._decode(raw, text, self.role)
        step = self.end.step(self._decision(m), 0)
        assert step.verdict == "accept", f"{step.rule}: cannot emit {m}"
        sent = [e["message"] for e in step.effects if e["effect"] == "send"]
        assert len(sent) == 1
        chosen_freely = {"text", "source", "origin", "kind", "next", "name"}
        for name, value in sent[0].items():
            assert name in chosen_freely or m[name] == value, f"{name}: {m[name]} != {value}"

    def _decision(self, m: Message) -> Do:
        tag = {"sid": SID, "turn": m.get("turn", self.end.turn.id)}
        way = "up" if self.role == "D" else "down"
        valid = 1 if m.get("final") else self.end.frame[way]
        media = {"valid": valid, "payload": m.get("payload")}
        device = {
            "wake_event": lambda: Do("wake", {"greeting": m["greeting"]}),
            "listen_open": lambda: Do("listen", {"mode": m["mode"], "pre": m["pre_samples"]}),
            "media": lambda: Do("frame", media),
            "listen_close": lambda: Do("stop", {"reason": m["reason"]}),
            "playout": lambda: Do("render", tag | {"stream": m["stream"]}),
            "cancel": lambda: Do("cancel", {"reason": m["reason"]}),
        }
        server = {
            "listen_close": lambda: Do("endpoint", tag | {"reason": m["reason"]}),
            "transcript": lambda: Do("text", tag | {"final": m["final"]}),
            "reply_begin": lambda: Do("reply", tag | {"kind": m["kind"]}),
            "media_begin": lambda: Do("begin", tag | {"role": m["role"]}),
            "media": lambda: Do("pcm", tag | media),
            "media_end": lambda: Do("finish", tag),
            "turn_end": lambda: Do("complete", tag | {"outcome": m["outcome"]}),
            "cancel": lambda: Do("cancel", {"reason": m["reason"]}),
        }
        return (device if self.role == "D" else server)[m["type"]]()


@pytest.mark.parametrize("vector", cases("messages"))
def test_message_vector(vector: Message) -> None:
    side = Side(vector["direction"][-1], vector["preconditions"])
    decided = ""
    assert len(vector["input"]) == len(vector["expected"])
    for step, expected in zip(vector["input"], vector["expected"], strict=True):
        raw = bytes.fromhex(step["hex"]) if "hex" in step else step["text"].encode()
        text = "text" in step or step.get("frame") == "text"
        if step["from"] == side.role:
            assert expected == {"result": "sent"}
            side.emit(raw, text)
            continue
        actual, decided = side.receive(raw, text)
        assert actual == expected, f"{decided}: {step}"
        assert not decided or decided in vector["rules"], f"decided by {decided}"


@pytest.mark.parametrize("vector", cases("admission"))
def test_admission_vector(vector: Message) -> None:
    given = json.loads(json.dumps(vector["preconditions"]))
    for request, expected in zip(vector["input"], vector["expected"], strict=True):
        if "revoke" in request:
            given["credentials"][request["revoke"]]["revoked"] = True
            assert expected == {"result": "close", "code": "policy", "close": 1008}
            continue
        status, rule = admit(given, request)
        assert ({"http": status}, rule in vector["rules"]) == (expected, True), rule


def test_vectors_cover_the_topics_and_cite_existing_rules() -> None:
    ids = [vector["id"] for _, vector in VECTORS]
    assert len(set(ids)) == len(ids)
    assert {vector["topic"] for _, vector in VECTORS} >= TOPICS
    cited = {rule for _, vector in VECTORS for rule in vector["rules"]}
    assert cited <= RULES
    prefixes = "|".join(sorted({rule[:3] for rule in RULES}))
    referenced = set(re.findall(rf"\b(?:{prefixes})-\d+\b", PROTOCOL))
    assert referenced and referenced <= RULES
    model = "".join((Path(__file__).parent / f"{n}.py").read_text() for n in ("roles", "harness"))
    assert RULES - cited - set(re.findall(r"[A-Z]{3}-\d+", model)) == NOT_EXECUTED


# ERR-1 is checked below. The deadlines need a clock and a transport, see SV-006 and FW-020.
NOT_EXECUTED = {"ERR-1", "FEN-7", "FEN-8"}


def test_close_numbers_follow_the_error_table() -> None:
    table = re.findall(r"^\|[^|]+\| `(\w+)` \| (\d{4}) \|$", PROTOCOL, re.MULTILINE)
    results = [result for _, vector in VECTORS for result in vector["expected"]]
    closes = {(r["code"], str(r["close"])) for r in results if r.get("result") == "close"}
    assert closes == set(table) - {("overload", "1013")}, "ERR-1"


def test_manifest_matches_the_files_and_the_document() -> None:
    manifest = json.loads((CONTRACT / "manifest.json").read_text())
    names = sorted(["lifecycle.md", *(f"vectors/{theme}.json" for theme in THEMES)])
    digests = {n: hashlib.sha256((CONTRACT / n).read_bytes()).hexdigest() for n in names}
    assert manifest["files"] == digests
    listing = "".join(f"{digests[name]}  {name}\n" for name in names)
    assert manifest["digest"] == hashlib.sha256(listing.encode()).hexdigest()
    for name in ("contract_revision", "vector_revision"):
        assert f"`{manifest[name]}`" in PROTOCOL
    assert f"`{manifest['contract_revision']}`" in LIFECYCLE


def test_worked_header_in_the_document_decodes_as_described() -> None:
    found = re.search(r"second downlink header in hexadecimal is `([0-9a-f ]+)`", PROTOCOL)
    assert found
    header = bytes.fromhex(found[1])
    assert len(header) == 16
    m = decode_media(header + b"\xd8", "down", 20, 512)
    assert (m["stream"], m["seq"], m["sample"], m["final"]) == (2, 1, 480, False)


def test_document_names_registered_metric_events() -> None:
    events = json.loads((ROOT / "contracts/metrics/metrics.v1.json").read_text())["events"]
    used = set(re.findall(r"`((?:device|server)_[a-z_]+)`", LIFECYCLE + PROTOCOL))
    assert used and used - {"device_offline"} <= events.keys()


@given(
    values=st.tuples(*[st.integers(0, 2**32 - 1)] * 3),
    final=st.booleans(),
    bit=st.integers(8, 31).filter(lambda bit: bit != 15),
)
def test_header_layout(values: tuple[int, int, int], final: bool, bit: int) -> None:
    fields = b"".join(value.to_bytes(4, "big") for value in values)
    header = bytes([1, final, 0, 0]) + fields
    m = decode_media(header + b"\x48", "up", 20, 512)
    assert (m["stream"], m["seq"], m["sample"], m["final"]) == (*values, final)
    flipped = (int.from_bytes(header, "big") ^ 1 << 127 - bit).to_bytes(16, "big")
    with pytest.raises(Outcome, match="MED-1"):
        decode_media(flipped + b"\x48", "up", 20, 512)
