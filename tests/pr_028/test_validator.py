"""Small independent examples for every supported validation keyword."""

import json
from pathlib import Path
from typing import Any

import pytest

from tools.schema.validator import DRAFT, Schema, parse

DOC = json.loads(Path("contracts/schema/control.schema.json").read_text())


@pytest.mark.parametrize(
    "rule,valid,invalid",
    [
        ({"type": "boolean"}, True, 1),
        ({"type": "integer"}, 1, True),
        ({"type": "integer"}, 1, 1.0),
        ({"type": "string"}, "", []),
        ({"type": "array"}, [], {}),
        ({"type": "object"}, {}, []),
        ({"const": 1}, 1, True),
        ({"enum": [True, "b"]}, "b", 1),
        ({"minimum": 2}, 2, 1),
        ({"maximum": 2}, 2, 3),
        ({"multipleOf": 2}, 4, 5),
        ({"pattern": "ab"}, "cab", "ac"),
        ({"minLength": 1}, "x", ""),
        ({"maxLength": 1}, "é", "xy"),
        ({"items": {"type": "integer"}}, [1], [1, False]),
        ({"minItems": 1}, [0], []),
        ({"maxItems": 1}, [0], [1, 2]),
        ({"uniqueItems": True}, [True, 1], [{"x": 1}, {"x": 1}]),
        ({"contains": {"const": 1}}, [0, 1], [0]),
        ({"properties": {"a": {"type": "string"}}}, {"x": 2}, {"a": 2}),
        ({"properties": {"a": False}}, {}, {"a": None}),
        ({"required": ["a"]}, {"a": 0}, {}),
        ({"additionalProperties": False}, {}, {"x": 1}),
        ({"dependentRequired": {"a": ["b"]}}, {"a": 1, "b": 2}, {"a": 1}),
        ({"anyOf": [{"const": 2}, {"const": 3}]}, 3, 0),
        ({"allOf": [{"minimum": 2}, {"maximum": 3}]}, 2, 4),
        ({"not": {"const": 2}}, 1, 2),
        ({"$defs": {"n": {"const": 4}}, "$ref": "#/$defs/n"}, 4, 5),
    ],
)
def test_keyword(rule: dict[str, Any], valid: object, invalid: object) -> None:
    schema = Schema({"$schema": DRAFT, **rule})
    assert schema.matches(valid)
    assert not schema.matches(invalid)


@pytest.mark.parametrize(
    "bad",
    [
        {"$schema": "wrong"},
        {"$defs": {"unused": {"unknown": 1}}},
        {"properties": {"a": {"format": "uuid"}}},
        {"type": "number"},
        {"anyOf": []},
        {"allOf": {}},
        {"not": None},
        {"enum": []},
        {"minimum": True},
        {"maximum": "3"},
        {"maxLength": -1},
        {"minItems": -1},
        {"multipleOf": 0},
        {"required": ["a", "a"]},
        {"dependentRequired": {"a": "x"}},
        {"uniqueItems": 1},
        {"pattern": "["},
        {"items": 3},
        {"additionalProperties": 0},
        {"contains": []},
        {"$ref": "#/$defs/absent"},
        {"$defs": {"a": {"$ref": "#/$defs/a"}}},
    ],
)
def test_bad_schema(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Schema({"$schema": DRAFT, **bad})


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a":1,"a":2}',
        b'{"x":1e500}',
        b'{"x":NaN}',
        b'{"x":"\\ud800"}',
        b'{"x":"\xff"}',
        b'{"x":' + b"[" * 8 + b"]" * 8 + b"}",
        json.dumps({"x": [0] * 65}).encode(),
        json.dumps({"x": "é" * 1025}, ensure_ascii=False).encode(),
        b"{}" + b" " * 8191,
    ],
)
def test_envelope(raw: bytes) -> None:
    with pytest.raises(ValueError):
        parse(raw)


def test_envelope_limits() -> None:
    assert parse(b"{}" + b" " * 8190) == {}
    assert type(parse(b'{"x":-0}')["x"]) is not int


def test_direction_and_extension() -> None:
    schema = Schema(DOC)
    message = dict(
        type="listen_close",
        v=1,
        sid="x",
        turn=1,
        stream=1,
        packets=0,
        samples=0,
        reason="endpoint",
        extra={"x": 0},
    )
    assert schema.matches(message)
    assert schema.matches(message, "S")
    assert not schema.matches(message, "D")
    for field, value in [("stream", 2), ("sid", "x\n"), ("v", 2), ("turn", 2**32)]:
        assert not schema.matches(message | {field: value})


def test_service_fields() -> None:
    schema = Schema(DOC)
    call = dict(type="call", v=1, sid="x", id="x", name="audio.get", args={}, ttl_ms=30000)
    assert schema.matches(call, "S")
    assert not schema.matches(call, "D")
    for field, value in [("args", []), ("name", "any"), ("ttl_ms", 30001), ("turn", 0)]:
        assert not schema.matches(call | {field: value})
    job = dict(type="job", v=1, sid="x", id="x", revision=1, state="queued", progress=100)
    for sender in "DS":
        assert schema.matches(job, sender)
        assert not schema.matches(job | {"progress": 101}, sender)


MANDATORY_CAPS = ["half_duplex", "cancel", "playout"]
ACK = dict(
    type="hello_ack",
    minor=0,
    up=20,
    down=20,
    max_payload=512,
    caps=MANDATORY_CAPS,
    resume_state="fresh",
    utc_ms=0,
)
SERVER_CLOSE = dict(type="listen_close", stream=1, reason="endpoint", packets=1, samples=320)
DEVICE_CLOSE = dict(type="listen_close", stream=1, reason="stop", packets=1, samples=1)


@pytest.mark.parametrize(
    "message,change",
    [
        (SERVER_CLOSE, dict(samples=0)),
        (SERVER_CLOSE, dict(samples=200)),
        (SERVER_CLOSE, dict(samples=321)),
        (DEVICE_CLOSE, dict(samples=0)),
        (ACK, dict(resume_state="context")),
        (ACK, dict(resume_state="expired")),
        (dict(type="turn_end", outcome="empty", next="idle"), dict(next="sleep")),
        (
            dict(
                type="playout",
                stream=2,
                accepted=1,
                played=480,
                queued_ms=0,
                underruns=0,
                drained=True,
            ),
            dict(queued_ms=1),
        ),
        (
            dict(
                type="playout",
                stream=2,
                accepted=0,
                played=0,
                queued_ms=0,
                underruns=0,
                drained=False,
            ),
            dict(played=480),
        ),
        (
            dict(
                type="playout",
                stream=2,
                accepted=0,
                played=0,
                queued_ms=0,
                underruns=0,
                drained=False,
            ),
            dict(queued_ms=1),
        ),
        (dict(type="media_end", stream=2, packets=0, samples=0), dict(samples=480)),
        (dict(type="media_end", stream=2, packets=1, samples=1), dict(samples=0)),
    ],
)
def test_context_free_denials(message: dict[str, Any], change: dict[str, Any]) -> None:
    schema = Schema(DOC)
    valid = dict(v=1, sid="x", **message)
    if message["type"] != "hello_ack":
        valid["turn"] = 1
    assert schema.matches(valid)
    assert not schema.matches(valid | change)


def test_close_and_resume_boundaries() -> None:
    schema = Schema(DOC)
    for sender, close in (("D", DEVICE_CLOSE), ("S", SERVER_CLOSE)):
        silence = dict(close, v=1, sid="x", turn=1, packets=0, samples=320)
        assert schema.matches(silence, sender)
        assert schema.matches(silence | {"samples": 0}, sender)
    for state in ("fresh", "context", "expired"):
        ack = dict(ACK, v=1, sid="x", caps=[*MANDATORY_CAPS, "resume"], resume_state=state)
        assert schema.matches(ack, "S")


def test_message_conditions() -> None:
    schema = Schema(DOC)
    error = dict(type="error", v=1, code="invalid_control", fatal=True)
    assert schema.matches(error, "S")
    assert not schema.matches(error | {"turn": 1}, "S")
    report = dict(type="cancelled", v=1, sid="x", turn=1, playback_stream=2)
    assert not schema.matches(report, "D")
    assert schema.matches(report | {"played": 0}, "D")
    interim = dict(type="transcript", v=1, sid="x", turn=1, text="", final=False)
    assert schema.matches(interim, "S")
    assert not schema.matches(interim | {"final": True}, "S")


def test_names_and_tools() -> None:
    schema = Schema(DOC)
    offer = dict(
        type="hello", v=1, minor=0, board="sim", build="x", up=[20], down=[20], max_payload=512
    )
    cue = dict(type="cue", v=1, sid="s1", turn=1, stream=2, sample=0)
    for name in ("future_2-A", "a" * 64, "tools.v2", "", "a" * 65):
        allowed = name in ("future_2-A", "a" * 64)
        caps = ["half_duplex", "cancel", "playout", name]
        assert schema.matches(offer | {"caps": caps}, "D") == allowed
        assert schema.matches(cue | {"emotion": name}, "S") == allowed
    msg = dict(type="capabilities", v=1, sid="s1", revision=1)
    assert schema.matches(msg | {"tools": ["volume", "status"]}, "D")
    assert not schema.matches(msg | {"tools": ["volume", "volume"]}, "D")
