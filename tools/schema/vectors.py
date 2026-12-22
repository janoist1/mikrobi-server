"""Check static declarations without replaying the PR-005 endpoint state machine."""

from collections import Counter

from tools.schema.media import check_committed_media, check_packet
from tools.schema.validator import ContractError, Object, Schema, parse, require

# Some lifecycle rules cover both malformed fields and legal shapes in the wrong
# context. Classify those exceptions independently of what the schema accepts.
EXCEPTIONS = {
    "sid-foreign": "state",
    "hello-payload-too-small": "shape",
    "ack-overlap-selected": "shape",
    "ack-mandatory-missing": "shape",
    "error-recoverable-before-hello": "shape",
    "error-recoverable-before-ack": "shape",
    "resume-pending-per-socket": "shape",
    "transcript-final-empty": "shape",
    "outcome-empty-next-sleep": "shape",
    "playout-drained-with-queue": "shape",
    "playout-beyond-accepted": "shape",
    "close-packet-without-samples": "shape",
    "close-inside-frame": "shape",
    "up-silence-too-long": "shape",
    "up-silence-partial-frame": "shape",
    "report-half": "shape",
    "report-from-server": "shape",
    "report-foreign-stream": "shape",
    "up-stream-future": "state",
    "down-stream-future": "state",
}
CLASSES = {
    "shape": "ENV-1 ENV-2 ENV-3 ENV-4 ENV-6 NEG-2 NEG-4 ERR-3 MED-1 MED-3",
    "negotiation": "ENV-5 NEG-3 NEG-5 NEG-6",
    "order": "NEG-1 TRN-1 TRN-2 TRN-3 TRN-4 HDX-1 FEN-2 MED-4 MED-5 MED-6",
    "state": "IDS-1 IDS-2 IDS-3 IDS-4 FEN-1 FEN-3 FEN-5 SES-4 TRN-5 MED-7 MED-8 MED-9 CLO-2 CLO-3 CLO-4",
}


def _category(vector: Object, result: str, binary: bool) -> str:
    if result == "discard":
        return "state"
    if result not in ("close", "cancel_turn"):
        return "positive"
    if vector["id"] in EXCEPTIONS:
        return EXCEPTIONS[vector["id"]]
    if binary and result == "close" and "IDS-3" in vector["rules"]:
        return "shape"
    for category, rules in CLASSES.items():
        if set(rules.split()).intersection(vector["rules"]):
            return category
    raise ContractError("unclassified denial")


def _control(schema: Schema, raw: bytes, sender: str) -> bool:
    try:
        msg = parse(raw)
    except (ValueError, RecursionError):
        return False
    if not schema.matches(msg, sender):
        return False
    if msg["type"] == "hello" and "resume" in msg:
        jobs = msg["resume"]["jobs"]
        return len({job["id"] for job in jobs}) == len(jobs)
    return True


def _profile(schema: Schema, profile: Object) -> None:
    ack = {**profile, "type": "hello_ack", "v": 1, "sid": "s1", "utc_ms": 0}
    require(schema.matches(ack, "S"), "selected profile")


def _outputs(
    schema: Schema, layout: Object, vector: Object, step: Object, expected: Object
) -> None:
    receiver = vector["direction"][-1]
    for key in ("replies", "messages"):
        for partial in expected.get(key, []):
            require(isinstance(partial, dict), "reply shape")
            if key == "messages" and partial.get("type") == "media":
                require(
                    step.get("event") == "unblock" and expected["result"] == "committed",
                    "committed media event",
                )
                profile = vector["preconditions"].get("negotiated", {})
                check_committed_media(layout, partial, receiver, profile)
                continue
            require(schema.matches({"v": 1, "sid": "s1", **partial}, receiver), "reply shape")
    if "selected" in expected:
        _profile(schema, expected["selected"])


def _wire(schema: Schema, layout: Object, vector: Object, step: Object, expected: Object) -> str:
    sender = step["from"]
    require(sender in ("D", "S"), "sender")
    require(set(step) in ({"from", "text"}, {"from", "hex"}, {"from", "hex", "frame"}), "wire step")
    require("frame" not in step or step["frame"] == "text", "frame kind")
    raw = step["text"].encode() if "text" in step else bytes.fromhex(step["hex"])
    binary = "hex" in step and "frame" not in step
    result = expected["result"]
    category = _category(vector, result, binary)
    if binary:
        way = "up" if sender == "D" else "down"
        denial = None
        if category == "shape":
            denial = next(r for r in ("ENV-1", "MED-1", "IDS-3", "MED-3") if r in vector["rules"])
        elif result == "close" and "NEG-1" in vector["rules"]:
            denial = "NEG-1"
        profile = vector["preconditions"].get("negotiated", {})
        check_packet(layout, raw, way, profile, expected, denial)
    else:
        require(_control(schema, raw, sender) == (category != "shape"), "control outcome")
    return category


def check_vector(vector: Object, schema: Schema, layout: Object) -> Counter[str]:
    """Every step must have one declared outcome. Never skip a stateful input's shape."""
    require(vector["direction"] in ("D->S", "S->D"), "direction")
    receiver = vector["direction"][-1]
    require(vector["input"] and vector["rules"], "empty vector")
    pre = vector["preconditions"]
    if "negotiated" in pre:
        _profile(schema, {"minor": 0, "resume_state": "fresh", **pre["negotiated"]})
    if "offer" in pre:
        require(schema.matches(pre["offer"], "D") and pre["offer"]["type"] == "hello", "offer")
    counts: Counter[str] = Counter()
    for step, expected in zip(vector["input"], vector["expected"], strict=True):
        result = expected["result"]
        if "event" in step:
            require(
                set(step) == {"event"} and step["event"] in ("block", "unblock", "reconnect"),
                "transport event",
            )
            require(result in ("committed", "close", "accept"), "event outcome")
            counts["event"] += 1
        else:
            local = step["from"] == receiver
            outcomes = (
                ("sent", "queued") if local else ("accept", "discard", "cancel_turn", "close")
            )
            require(result in outcomes, "outcome direction")
            counts[_wire(schema, layout, vector, step, expected)] += 1
        _outputs(schema, layout, vector, step, expected)
    return counts
