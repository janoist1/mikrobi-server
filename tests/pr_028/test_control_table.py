"""Independent v1.0-rc3 field inventory. Relocking must not approve changed controls."""

import json
from pathlib import Path
from typing import Any

from tools.schema.bindings import declaration
from tools.schema.validator import canonical

type Fields = dict[str, Any]


def integer(low: int = 0, high: int = 2**32 - 1) -> Fields:
    return dict(type="integer", minimum=low, maximum=high)


def choices(names: str) -> Fields:
    return {"enum": names.split()}


def distinct(items: Fields, limit: int = 64) -> Fields:
    return dict(type="array", items=items, maxItems=limit, uniqueItems=True)


UINT = integer()
ID = integer(1)
OPAQUE = {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,64}(?![\s\S])"}
TEXT = dict(type="string", maxLength=2048)
BOOL = dict(type="boolean")
OBJECT = dict(type="object")
CLOCK = integer(0, 2**53 - 1)
DURATION = dict(type="integer", enum=[20, 40, 60])
DURATIONS = dict(distinct(DURATION, 3), minItems=1)
MANDATORY = [dict(contains={"const": k}) for k in ("half_duplex", "cancel", "playout")]
SELECTED = choices(
    "half_duplex cancel playout silence tools vision bag schedule tuning expressions jobs resume"
)
TOOL = choices(
    "status volume audio.get audio.set camera.capture wifi.setup schedule.list schedule.set "
    "schedule.clear bag.scan bag.select bag.rename bag.contents bag.play bag.light bag.upload "
    "bag.remove job.status job.cancel"
)
JOB = dict(type="object", properties=dict(id=OPAQUE, revision=UINT), required=["id", "revision"])
RESUME = dict(
    type="object",
    properties=dict(sid=OPAQUE, turn=UINT, jobs=distinct(JOB, 16)),
    required=["sid", "turn", "jobs"],
)
SESSION = dict(sid=OPAQUE)
TURN = dict(SESSION, turn=ID)
UP = dict(TURN, stream=integer(1) | {"not": {"multipleOf": 2}})
DOWN = dict(TURN, stream=dict(integer(2), multipleOf=2))
SPEECH = dict(UP, sample=UINT)
CLOSE = dict(UP, packets=UINT, samples=UINT)
PROFILE = dict(minor=UINT, max_payload=integer(512, 1275))
SERVICE = dict(SESSION, id=OPAQUE)
CORRELATION = dict(turn=ID)

# (Senders, message) -> (required beyond type and v, optional).
TABLE: dict[tuple[str, str], tuple[Fields, Fields]] = {
    ("D", "hello"): (
        dict(
            PROFILE,
            board=choices("t25s sim web"),
            build=OPAQUE,
            up=DURATIONS,
            down=DURATIONS,
            caps=dict(distinct(OPAQUE), allOf=MANDATORY),
        ),
        dict(resume=RESUME),
    ),
    ("S", "hello_ack"): (
        dict(
            PROFILE,
            sid=OPAQUE,
            up=DURATION,
            down=DURATION,
            caps=dict(distinct(SELECTED), allOf=MANDATORY),
            resume_state=choices("fresh context expired"),
            utc_ms=CLOCK,
        ),
        {},
    ),
    ("DS", "error"): (dict(code=TEXT, fatal=BOOL), dict(TURN, stream=ID, retry_ms=UINT)),
    ("DS", "goodbye"): (dict(SESSION, reason=choices("idle sleep shutdown update reconnect")), {}),
    ("D", "wake_event"): (dict(TURN, source=choices("model_a model_b button"), greeting=BOOL), {}),
    ("D", "listen_open"): (
        dict(
            UP,
            origin=choices("wake button resume"),
            mode=choices("auto manual"),
            pre_samples=integer(0, 8000),
        ),
        {},
    ),
    ("D", "speech_start"): (SPEECH, {}),
    ("D", "speech_progress"): (dict(SPEECH, voiced=BOOL), {}),
    ("D", "speech_end"): (SPEECH, {}),
    ("D", "silence"): (dict(SPEECH, samples=dict(integer(320, 4800), multipleOf=320)), {}),
    ("D", "listen_close"): (dict(CLOSE, reason=choices("stop limit")), {}),
    ("S", "listen_close"): (
        dict(CLOSE, reason=choices("endpoint timeout"), samples=dict(UINT, multipleOf=320)),
        {},
    ),
    ("S", "transcript"): (dict(TURN, text=TEXT, final=BOOL), {}),
    ("S", "reply_begin"): (dict(TURN, kind=choices("answer greeting notice story")), {}),
    ("S", "media_begin"): (dict(DOWN, role=choices("answer filler greeting notice story")), {}),
    ("S", "cue"): (dict(DOWN, sample=UINT, emotion=OPAQUE), dict(caption=TEXT)),
    ("S", "media_end"): (dict(DOWN, packets=UINT, samples=UINT), {}),
    ("D", "playout"): (
        dict(DOWN, accepted=UINT, played=UINT, queued_ms=UINT, underruns=UINT, drained=BOOL),
        {},
    ),
    ("S", "turn_end"): (
        dict(
            TURN, outcome=choices("ok empty failed busy expired"), next=choices("listen idle sleep")
        ),
        {},
    ),
    ("DS", "cancel"): (
        dict(TURN, reason=choices("button superseded timeout backpressure media_gap shutdown")),
        dict(stream=ID),
    ),
    ("D", "cancelled"): (TURN, dict(playback_stream=DOWN["stream"], played=UINT)),
    ("S", "cancelled"): (TURN, {}),
    ("D", "capabilities"): (dict(SESSION, revision=UINT, tools=distinct(TOOL)), CORRELATION),
    ("S", "call"): (dict(SERVICE, name=TOOL, args=OBJECT, ttl_ms=integer(1, 30000)), CORRELATION),
    ("D", "result"): (
        dict(SERVICE, status=choices("ok accepted pending busy denied invalid failed unknown")),
        dict(CORRELATION, data=OBJECT),
    ),
    ("DS", "job"): (
        dict(
            SERVICE,
            revision=UINT,
            state=choices("queued running waiting_idle uploading done failed cancelled"),
            progress=integer(0, 100),
        ),
        dict(CORRELATION, reason=TEXT),
    ),
    ("DS", "job_ack"): (dict(SERVICE, revision=UINT), CORRELATION),
    ("D", "notify"): (dict(TURN, kind=choices("departure job_done"), ref=OPAQUE, args=OBJECT), {}),
    ("D", "health"): (dict(SESSION, uptime_ms=CLOCK, counters={"$ref": "#/$defs/counters"}), {}),
    ("D", "timing"): (dict(TURN, marks={"$ref": "#/$defs/marks"}), {}),
}


def expand(value: Any, defs: Fields) -> Any:
    """Compare field constraints independent of shared definition names."""
    if isinstance(value, list):
        return [expand(item, defs) for item in value]
    if not isinstance(value, dict):
        return value
    if "$ref" in value:
        name = value["$ref"].removeprefix("#/$defs/")
        if name in ("marks", "counters"):  # Independently checked against telemetry.json.
            return value
        assert len(value) == 1
        return expand(defs[name], defs)
    return {key: expand(item, defs) for key, item in value.items()}


def test_control_table() -> None:
    schema = json.loads(Path("contracts/schema/control.schema.json").read_bytes())
    defs = schema["$defs"]
    tables = declaration("cpp", schema, {}, "fixture")["controls"]
    for sender in ("D", "S"):
        expected = {name: row for (directions, name), row in TABLE.items() if sender in directions}
        assert tables[sender].keys() == expected.keys()
        for ref in defs[sender]["anyOf"]:
            msg = defs[ref["$ref"].split("/")[-1]]
            name = msg["properties"]["type"]["const"]
            required, optional = expected[name]
            required = dict(required, type={"const": name}, v={"const": 1})
            assert tables[sender][name] == dict(
                required=sorted(required), optional=sorted(optional)
            )
            fields = required | optional
            if (sender, name) == ("S", "cancelled"):
                fields.update(playback_stream=False, played=False)
            assert msg["type"] == "object"
            assert canonical(expand(msg["properties"], defs)) == canonical(fields), (sender, name)

    fatal, recoverable = defs["error"]["anyOf"]
    assert fatal["properties"]["code"] == choices(
        "unsupported_profile invalid_control invalid_media policy too_large overload"
    )
    assert recoverable["properties"]["code"] == choices(
        "busy expired device_offline unsupported_tool invalid_argument media_gap provider_timeout retry_capture"
    )
