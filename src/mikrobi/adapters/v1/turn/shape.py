"""The device's controls of the frozen v1.0 schema: ENV-4, ENV-5 and ERR-3, and what
services-v1.0 (PR-016) adds for `result` and `notify`.

The tables are pinned to both contracts by tests. ENV-1 to ENV-3 ran before, in
`parse_control`. The closed maps of `health` and `timing` belong to the session's records.
"""

from collections.abc import Callable
from typing import Any

from mikrobi.adapters.v1.control import ControlError, identifier, uint

type Message = dict[str, Any]
type Rule = Callable[[object], object]

FATAL = "unsupported_profile invalid_control invalid_media policy too_large overload".split()
RECOVERABLE = (
    "busy expired device_offline unsupported_tool invalid_argument media_gap provider_timeout"
    " retry_capture"
).split()
TOOLS = (
    "status volume audio.get audio.set camera.capture wifi.setup schedule.list schedule.set"
    " schedule.clear bag.scan bag.select bag.rename bag.contents bag.play bag.light bag.upload"
    " bag.remove job.status job.cancel"
).split()


def _require(condition: bool) -> None:
    if not condition:
        raise ControlError()


def _number(low: int = 0, high: int = 0xFFFFFFFF, *, step: int = 1, rest: int = 0) -> Rule:
    def check(value: object) -> None:
        number = uint(value, high)
        _require(number >= low and number % step == rest)

    return check


def _word(*words: str) -> Rule:
    return lambda value: _require(isinstance(value, str) and value in words)


def _kind(kind: type) -> Rule:
    return lambda value: _require(type(value) is kind)


def _text(value: object) -> None:
    _require(isinstance(value, str))  # ENV-1 has limited its bytes.


def _tools(value: object) -> None:
    _require(isinstance(value, list))
    assert isinstance(value, list)
    for name in value:
        _word(*TOOLS)(name)
    _require(len(set(value)) == len(value))


def _digits(value: object) -> None:
    """Every number at any depth. The parser keeps other spellings, -0 included, as floats."""
    if isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            _digits(item)
    elif isinstance(value, float) or type(value) is int:
        uint(value)


def _job(m: Message) -> bool:
    """An accepted operation names the job that carries it on."""
    if m["status"] == "accepted":
        identifier(m.get("data", {}).get("job_id"))
    return True


def _notice(m: Message) -> bool:
    for name in ("id",) if m["kind"] == "job_done" else ("stop", "route"):
        identifier(m["args"].get(name))
    _digits(m["args"])
    return True


COUNT = _number()
ID = _number(1)
UPLOAD = _number(1, step=2, rest=1)
PLAYBACK = _number(2, step=2)
FLAG = _kind(bool)
OBJECT = _kind(dict)
TURN = {"turn": ID}
CAPTURE = {**TURN, "stream": UPLOAD}
HINT = {**CAPTURE, "sample": COUNT}
JOB = {"turn?": ID, "id": identifier, "revision": COUNT}

FIELDS: dict[str, dict[str, Rule]] = {
    "error": {
        "code": _word(*FATAL, *RECOVERABLE),
        "fatal": FLAG,
        "turn?": ID,
        "stream?": ID,
        "retry_ms?": COUNT,
    },
    "goodbye": {"reason": _word("idle", "sleep", "shutdown", "update", "reconnect")},
    "wake_event": {**TURN, "source": _word("model_a", "model_b", "button"), "greeting": FLAG},
    "notify": {**TURN, "kind": _word("departure", "job_done"), "ref": identifier, "args": OBJECT},
    "listen_open": {
        **CAPTURE,
        "origin": _word("wake", "button", "resume"),
        "mode": _word("auto", "manual"),
        "pre_samples": _number(0, 8000),
    },
    "speech_start": HINT,
    "speech_progress": {**HINT, "voiced": FLAG},
    "speech_end": HINT,
    "silence": {**HINT, "samples": _number(320, 4800, step=320)},
    "listen_close": {
        **CAPTURE,
        "reason": _word("stop", "limit"),
        "packets": COUNT,
        "samples": COUNT,
    },
    "playout": {
        **TURN,
        **{"stream": PLAYBACK, "accepted": COUNT, "played": COUNT, "queued_ms": COUNT},
        **{"underruns": COUNT, "drained": FLAG},
    },
    "cancel": {
        **TURN,
        "reason": _word(
            *("button", "superseded", "timeout", "backpressure", "media_gap", "shutdown")
        ),
        "stream?": ID,
    },
    "cancelled": {**TURN, "playback_stream?": PLAYBACK, "played?": COUNT},
    "health": {"uptime_ms": _number(0, 2**53 - 1), "counters": OBJECT},
    "timing": {**TURN, "marks": OBJECT},
    "capabilities": {"turn?": ID, "revision": COUNT, "tools": _tools},
    "result": {
        "turn?": ID,
        "id": identifier,
        "status": _word(
            *("ok", "accepted", "pending", "busy", "denied", "invalid", "failed", "unknown")
        ),
        "data?": OBJECT,
    },
    "job": {
        **JOB,
        "state": _word(
            *("queued", "running", "waiting_idle", "uploading", "done", "failed", "cancelled")
        ),
        "progress": _number(0, 100),
        "reason?": _text,
    },
    "job_ack": JOB,
}
# What must also hold between the fields, whatever the state of the turn.
RELATIONS: dict[str, Callable[[Message], bool]] = {
    "error": lambda m: (
        m["code"] in (FATAL if m["fatal"] else RECOVERABLE)
        and ("turn" in m or "stream" not in m)
        and ("sid" in m or "turn" not in m)
    ),
    "listen_close": lambda m: not m["packets"] or m["samples"] > 0,
    "playout": lambda m: (
        (m["accepted"] > 0 or not (m["played"] or m["queued_ms"]))
        and not (m["drained"] and m["queued_ms"])
    ),
    "cancelled": lambda m: ("playback_stream" in m) == ("played" in m),
    "result": _job,
    "notify": _notice,
}
GATES = {"silence": "silence", "capabilities": "tools", "result": "tools"}
GATES |= {"job": "jobs", "job_ack": "jobs"}
NOTICES = {"departure": "schedule", "job_done": "jobs"}


def check_control(message: Message, sid: str, caps: frozenset[str]) -> Message:
    """Pre: parsed, after the hello. Post: only the declared members of a legal control.

    A member that is not declared is ignored, so nothing behind this can read it.
    """
    kind = message.get("type")
    fields = FIELDS.get(kind) if isinstance(kind, str) else None
    if fields is None or type(message.get("v")) is not int:
        raise ControlError()
    if message["v"] != 1:
        raise ControlError("unsupported_profile")
    # A device that refuses the acknowledgement does not adopt its sid (ERR-1).
    refusal = kind == "error" and message.get("fatal") is True and "sid" not in message
    _require(refusal or message.get("sid") == sid)
    known = {name: value for name, value in message.items() if name in ("type", "sid")}
    for declared, rule in fields.items():
        name = declared.removesuffix("?")
        if name in message or name == declared:
            rule(message.get(name))
            known[name] = message[name]
    if kind in RELATIONS:
        _require(RELATIONS[kind](known))
    gate = NOTICES[known["kind"]] if kind == "notify" else GATES.get(str(kind))
    _require(gate is None or gate in caps)
    return known
