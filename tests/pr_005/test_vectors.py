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
    MANDATORY,
    RATE,
    Do,
    Endpoint,
    Message,
    Outcome,
    Policy,
    Prefix,
    Receive,
    Step,
    Stream,
    Turn,
)
from tests.pr_005.roles import SELECTED, Device, Record, Scope, Server
from tests.pr_005.wire import admit, check_control, decode_media, parse_text, well_formed

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts/v1"
PROTOCOL = (ROOT / "docs/PROTOCOL.md").read_text()
METRICS = json.loads((ROOT / "contracts/metrics/metrics.v1.json").read_text())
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
    unnegotiated-type demo-grant revoked-token utf8 resume media-selection telemetry
    outcome playback-report
    """.split()
)
SID = "s1"


def cases(kind: str) -> list[Any]:
    return [pytest.param(vector, id=vector["id"]) for k, vector in VECTORS if k == kind]


class Side:
    """The endpoint under test, set up from a vector's preconditions."""

    def __init__(self, role: str, given: Message) -> None:
        self.role, self.peer = role, "S" if role == "D" else "D"
        self.end: Endpoint = Device() if role == "D" else Server()
        self.max_payload = 512
        self.inspected = 0
        self.end.inspect = self._inspect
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
            kind = "answer" if opened["up"] else "greeting"
            self.end.turn = Turn(turn["id"], turn["phase"], turn["phase"], opener=kind, kind=kind)
            self.end.active = True
        if live := state.get("stream"):
            way = "up" if live["id"] % 2 else "down"
            stream = Stream(live["id"], self.end.frame[way], live["packets"], live["samples"])
            stream.ended, stream.role = turn["phase"] == "draining", self.end.turn.kind
            counts = live["packets"], live["samples"]
            stream.sent = Prefix(*counts, ended=stream.ended, path=[counts])
            self.end.streams[way], self.end.turn.streams = stream, {stream.id}
            if way == "down":
                self.end.turn.outputs = [stream]
            else:
                self.end.turn.capture, self.end.turn.upload = stream, stream.id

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
        self.end.policy, self.end.scope = Policy(**server), Scope(**given.get("scope", {}))
        self.end.now_ms = 100_000
        for sid, old in given.get("records", {}).items():
            ended = 100_000 - old["age_ms"]
            record = Record(Scope(**old["scope"]), old["last_retired_turn"], ended, ())
            self.end.records[sid] = record

    def _inspect(self, media: Message) -> bool:
        self.inspected += 1
        way = self.end.incoming
        frame_ms = self.end.frame[way] * 1000 // RATE[way]
        return well_formed(bytes.fromhex(media["payload"]), frame_ms)

    def local(self, event: str) -> Message:
        """Something that happens to the side under test without a message."""
        if event in {"block", "unblock"}:
            effects = self.end.step(Do(event)).effects
            assert {e["effect"] for e in effects} <= {"send"}
            return {"result": "committed", "messages": [e["message"] for e in effects]}
        assert event == "reconnect" and isinstance(self.end, Server)
        step = self.end.step(Do("admit", {"scope": self.end.scope}), 100_000)
        if not step.effects:
            return {"result": step.verdict}
        (closed,) = step.effects
        return {"result": closed.pop("effect")} | closed

    def _decode(self, raw: bytes, text: bool, sender: str) -> Message:
        if text:
            return check_control(parse_text(raw), sender, self.end.sid, self.end.caps)
        if self.end.state == "negotiating":
            return {"type": "media"}
        way = "up" if sender == "D" else "down"
        frame_ms = self.end.frame[way] * 1000 // RATE[way]
        return decode_media(raw, way, frame_ms, self.max_payload)

    def receive(self, raw: bytes, text: bool) -> tuple[Message, str]:
        try:
            message = self._decode(raw, text, self.peer)
        except Outcome as out:
            return {"result": "close", "code": out.code, "close": out.close}, out.rule
        inspected = self.inspected
        step = self.end.step(Receive(message), 100_000)
        assert step.rule != "IDS-3" or self.inspected == inspected, "MED-2: inspected too early"
        return self._describe(message, step, raw), step.rule

    def _describe(self, m: Message, step: Step, raw: bytes) -> Message:
        sent = [e["message"] for e in step.effects if e["effect"] == "send"]
        shown = {e["effect"]: e for e in step.effects if "message" not in e}
        match step.verdict:
            case "discard":
                assert not step.effects, f"a discard had effects: {step.effects}"
                return {"result": "discard"}
            case "fatal":
                assert not sent and shown.keys() <= {"mute"}
                return {"result": "close", "code": step.code, "close": step.close}
            case "cancel_turn":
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
            end = shown["boundary"]
            result |= {"packets": end["packets"], "valid_samples": end["samples"]}
            result["trimmed_samples"] = end["trimmed"]
        elif m["type"] in {"hello", "hello_ack"}:
            profile = sent[0] if sent else shown["open"]
            result["selected"] = {name: profile[name] for name in SELECTED}
            if "context" in shown:
                result["restored_turns"] = [turn for _, turn in shown["context"]["turns"]]
        elif m["type"] == "cancel":
            result["replies"] = sent
        return result

    def emit(self, raw: bytes, text: bool) -> Message:
        """Replay a local decision and require exactly the message that the vector shows."""
        m = self._decode(raw, text, self.role)
        step = self.end.step(self._decision(m), 0)
        assert step.verdict == "accept", f"{step.rule}: cannot emit {m}"
        sent = [e["message"] for e in step.effects if e["effect"] == "send"]
        if waiting := not sent:
            sent = [e["message"] for e in step.effects if e["effect"] == "queue"]
        assert len(sent) == 1
        chosen_freely = {"text", "source", "origin", "ref", "args", "name"}
        for name, value in sent[0].items():
            assert name in chosen_freely or m[name] == value, f"{name}: {m[name]} != {value}"
        return {"result": "queued" if waiting else "sent"}

    def _decision(self, m: Message) -> Do:
        tag = {"sid": SID, "turn": m.get("turn", self.end.turn.id)}
        on_stream = tag | {"stream": m.get("stream")}
        way = "up" if self.role == "D" else "down"
        valid = 1 if m.get("final") else self.end.frame[way]
        media = {"valid": valid, "payload": m.get("payload")}
        work = {"work": self.end.turn.work}
        device = {
            "wake_event": lambda: Do("wake", {"greeting": m["greeting"]}),
            "notify": lambda: Do("notify", {"kind": m["kind"]}),
            "silence": lambda: Do("silence", {"samples": m["samples"], **work}),
            "listen_open": lambda: Do(
                "listen", {"mode": m["mode"], "pre": m["pre_samples"], **work}
            ),
            "media": lambda: Do("frame", media | work),
            "listen_close": lambda: Do("stop", {"reason": m["reason"], **work}),
            "playout": lambda: Do("render", on_stream),
            "cancel": lambda: Do("cancel", {"reason": m["reason"]}),
        }
        server = {
            "listen_close": lambda: Do("endpoint", on_stream | {"reason": m["reason"]}),
            "transcript": lambda: Do("text", tag | {"final": m["final"]}),
            "reply_begin": lambda: Do("reply", tag | {"kind": m["kind"]}),
            "media_begin": lambda: Do("begin", tag | {"role": m["role"]}),
            "media": lambda: Do("pcm", on_stream | media),
            "media_end": lambda: Do("finish", on_stream),
            "turn_end": lambda: Do(
                "complete", tag | {"outcome": m["outcome"], "following": m["next"]}
            ),
            "cancel": lambda: Do("cancel", {"reason": m["reason"]}),
        }
        return (device if self.role == "D" else server)[m["type"]]()


@pytest.mark.parametrize("vector", cases("messages"))
def test_message_vector(vector: Message) -> None:
    side = Side(vector["direction"][-1], vector["preconditions"])
    decided = ""
    assert len(vector["input"]) == len(vector["expected"])
    for step, expected in zip(vector["input"], vector["expected"], strict=True):
        if "event" in step:
            assert side.local(step["event"]) == expected
            continue
        raw = bytes.fromhex(step["hex"]) if "hex" in step else step["text"].encode()
        text = "text" in step or step.get("frame") == "text"
        if step["from"] == side.role:
            assert side.emit(raw, text) == expected
            continue
        actual, decided = side.receive(raw, text)
        assert actual == expected, f"{decided}: {step}"
        assert not decided or decided in vector["rules"], f"decided by {decided}"


class Admitted:
    """The live session behind an accepted upgrade, with an unfinished turn."""

    def __init__(self, server: Server, resume: Message | None = None) -> None:
        self.server = server
        caps = [*MANDATORY, "tools", "resume"]
        hello = {"type": "hello", "minor": 0, "board": "t25s", "max_payload": 512, "caps": caps}
        hello |= {"up": [20], "down": [20]} | ({"resume": resume} if resume else {})
        server.step(Do("admit", {"scope": Scope("robot-a", "device-a", "home-a")}))
        (ack,) = [e["message"] for e in server.step(Receive(hello)).effects if "message" in e]
        self.sid, self.resume_state = ack["sid"], ack["resume_state"]
        opened = server.step(Receive({"type": "wake_event", "turn": 1, "greeting": True}))
        assert opened.verdict == "accept"

    def revoke(self) -> Message:
        """The socket closes, the turn is fenced and nothing is left to resume."""
        (closed,) = self.server.step(Do("revoke", {"principal": "robot-a"})).effects
        late = {"sid": self.sid, "turn": 1, "call": "c1"}
        assert self.server.step(Do("tool", late)).verdict == "refuse"
        assert self.server.step(Receive({"type": "cancel", "turn": 1})).verdict == "discard"
        offer = {"sid": self.sid, "turn": 0, "jobs": []}
        assert Admitted(self.server, offer).resume_state == "expired"
        return {"result": closed["effect"], "code": closed["code"], "close": closed["close"]}


@pytest.mark.parametrize("vector", cases("admission"))
def test_admission_vector(vector: Message) -> None:
    given = json.loads(json.dumps(vector["preconditions"]))
    live = None
    for request, expected in zip(vector["input"], vector["expected"], strict=True):
        if "revoke" in request:
            given["credentials"][request["revoke"]]["revoked"] = True
            assert live and live.revoke() == expected
            continue
        status, rule = admit(given, request)
        live = Admitted(Server()) if status == 101 else live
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


# The deadlines need a clock and a transport, see SV-006 and FW-020.
NOT_EXECUTED = {"FEN-7", "FEN-8"}


def test_close_numbers_follow_the_error_table() -> None:
    table = re.findall(r"^\|[^|]+\| `(\w+)` \| (\d{4}) \|$", PROTOCOL, re.MULTILINE)
    results = [result for _, vector in VECTORS for result in vector["expected"]]
    closes = {(r["code"], str(r["close"])) for r in results if r.get("result") == "close"}
    assert closes == set(table) - {("overload", "1013")}, "ERR-1"


def test_manifest_matches_the_files_and_the_document() -> None:
    manifest = json.loads((CONTRACT / "manifest.json").read_text())
    names = sorted(
        ["lifecycle.md", "telemetry.json", *(f"vectors/{theme}.json" for theme in THEMES)]
    )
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
    used = set(re.findall(r"`((?:device|server)_[a-z_]+)`", LIFECYCLE + PROTOCOL))
    assert used and used - {"device_offline"} <= METRICS["events"].keys()


def test_abort_budget_starts_where_the_metrics_start() -> None:
    """FEN-7 and PROTOCOL.md quote the start and the end marks of every local 100 ms interval."""
    intervals = json.loads((ROOT / "contracts/metrics/intervals.v1.json").read_text())["intervals"]
    gated = [
        interval
        for interval in intervals.values()
        if interval["gate"] == {"max": {"lte_us": 100_000}}
        and interval["start"].partition("_")[2] == "abort_received"
        and not interval["start"].startswith("recorder")
    ]
    (rule,) = re.findall(r"^- \*\*FEN-7 .*$", LIFECYCLE, re.MULTILINE)
    (prose,) = re.findall(r"^Teardown has two tiers\. .*$", PROTOCOL, re.MULTILINE)
    starts, ends = {i["start"] for i in gated}, {i["end"] for i in gated}
    assert starts == {"device_abort_received", "server_abort_received"}
    budget = re.compile(r"100 ms of receiving or detecting the abort \(`(\w+)`, `(\w+)`\)")
    for text in (rule, prose):
        assert [set(found) for found in budget.findall(text)] == [starts]
    assert ends <= set(re.findall(r"`(\w+)`", rule))


def test_telemetry_registry_follows_the_metrics() -> None:
    registry = json.loads((CONTRACT / "telemetry.json").read_text())
    fields = METRICS["privacy"]["record"]["fields"]["counters"]["fields"]
    assert registry["metrics"] == METRICS["revision"]
    for name, limits in registry["types"].items():
        field = METRICS["field_types"][name]
        assert limits == [field["minimum"], field["maximum"]]
    counters, marks = dict(registry["counters"]), registry["marks"]["offset_us"]
    events = [*counters.pop("offset_us"), *marks]
    device = {name for name in METRICS["events"] if name.startswith("device_")}
    assert sorted(events) == sorted(device - {"device_queue_sampled"})
    for name, keys in counters.items():
        assert {fields[key]["ref"] for key in keys} == {name}
    assert registry["codes"]["fault_phase"] == METRICS["phases"]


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
