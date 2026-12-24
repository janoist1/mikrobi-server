"""Minimal byte-level decoder for the v1 vectors, written from PROTOCOL.md alone.

It covers the voice envelope. PR-016 owns the shapes of the device service messages.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from tests.pr_005.model import RATE, Message, Outcome, fatal_unless

HEADER = 16
TEXT_LIMIT, DEPTH_LIMIT, ARRAY_LIMIT, STRING_LIMIT = 8192, 8, 64, 2048
OPAQUE = re.compile(r"[A-Za-z0-9_-]{1,64}", re.ASCII)
TOOL = re.compile(r"[a-z]{1,16}(\.[a-z]{1,16})?", re.ASCII)

U32 = range(2**32)
ID = range(1, 2**32)
OPTIONAL = "?"


@dataclass(frozen=True)
class Items:
    """A list of distinct values. Objects are told apart by their `id`."""

    rule: Any
    least: int
    most: int


@dataclass(frozen=True)
class Numbers:
    """A flat closed object. Every member is a known key with an integer in its range."""

    ranges: dict[str, range]


def _telemetry(message: str) -> Numbers:
    path = Path(__file__).resolve().parents[2] / "contracts/v1/telemetry.json"
    registry = json.loads(path.read_text())
    ranges = {name: range(low, high + 1) for name, (low, high) in registry["types"].items()}
    keys = {key: ranges[name] for name, listed in registry[message].items() for key in listed}
    codes = {name: range(1, len(values) + 1) for name, values in registry["codes"].items()}
    return Numbers(keys | (codes if message == "counters" else {}))


# Field rules: a range, a tuple of enum values, a set of integers, OPAQUE, a Python type, or one of
# the classes above. A nested dict holds the field rules of an object. "name?" is optional.
STREAM = {"turn": ID, "stream": ID}
CLOSE = {**STREAM, "packets": U32, "samples": U32}
CANCEL_REASONS = ("button", "superseded", "timeout", "backpressure", "media_gap", "shutdown")
FATAL_CODES = (
    *("unsupported_profile", "invalid_control", "invalid_media", "policy", "too_large", "overload"),
)
RECOVERABLE_CODES = (
    *("busy", "expired", "device_offline", "unsupported_tool", "invalid_argument", "media_gap"),
    *("provider_timeout", "retry_capture"),
)
ROLES = ("answer", "filler", "greeting", "notice", "story")
OFFER = {"minor": U32, "max_payload": U32, "caps": Items(OPAQUE, 0, ARRAY_LIMIT)}
DURATIONS = Items({20, 40, 60}, 1, 3)
JOBS = Items({"id": OPAQUE, "revision": U32}, 0, 16)
EITHER: dict[str, dict[str, Any]] = {
    "error": {
        "code": FATAL_CODES + RECOVERABLE_CODES,
        "fatal": bool,
        "turn?": ID,
        "stream?": ID,
        "retry_ms?": U32,
    },
    "goodbye": {"reason": ("idle", "sleep", "shutdown", "update", "reconnect")},
    "cancel": {"turn": ID, "reason": CANCEL_REASONS, "stream?": ID},
    "cancelled": {"turn": ID, "playback_stream?": ID, "played?": U32},
}
FROM_DEVICE: dict[str, dict[str, Any]] = {
    "hello": {
        **{**OFFER, "board": str, "build": OPAQUE, "up": DURATIONS, "down": DURATIONS},
        "resume?": {"sid": OPAQUE, "turn": U32, "jobs": JOBS},
    },
    "wake_event": {"turn": ID, "source": ("model_a", "model_b", "button"), "greeting": bool},
    "notify": {"turn": ID, "kind": ("departure", "job_done"), "ref": OPAQUE, "args": dict},
    "listen_open": {
        **STREAM,
        "origin": ("wake", "button", "resume"),
        "mode": ("auto", "manual"),
        "pre_samples": range(8001),
    },
    "speech_start": {**STREAM, "sample": U32},
    "speech_progress": {**STREAM, "sample": U32, "voiced": bool},
    "speech_end": {**STREAM, "sample": U32},
    "silence": {**STREAM, "sample": U32, "samples": U32},
    "listen_close": {**CLOSE, "reason": ("stop", "limit")},
    "playout": {
        **STREAM,
        **{"accepted": U32, "played": U32, "queued_ms": U32, "underruns": U32, "drained": bool},
    },
    "health": {"uptime_ms": range(2**53), "counters": _telemetry("counters")},
    "timing": {"turn": ID, "marks": _telemetry("marks")},
    "capabilities": {"revision": U32, "tools": Items(str, 0, ARRAY_LIMIT)},
    "result": {
        "id": OPAQUE,
        "status": ("ok", "accepted", "pending", "failed", "busy", "denied", "invalid", "unknown"),
        "data?": dict,
    },
}
FROM_SERVER: dict[str, dict[str, Any]] = {
    "hello_ack": {
        **{**OFFER, "sid": OPAQUE, "up": U32, "down": U32, "utc_ms": range(2**53)},
        "resume_state": ("fresh", "context", "expired"),
    },
    "listen_close": {**CLOSE, "reason": ("endpoint", "timeout")},
    "transcript": {"turn": ID, "text": str, "final": bool},
    "reply_begin": {"turn": ID, "kind": ("answer", "greeting", "notice", "story")},
    "media_begin": {**STREAM, "role": ROLES},
    "cue": {**STREAM, "sample": U32, "emotion": OPAQUE, "caption?": str},
    "media_end": CLOSE,
    "turn_end": {
        "turn": ID,
        "outcome": ("ok", "empty", "failed", "busy", "expired"),
        "next": ("listen", "idle", "sleep"),
    },
    "call": {"id": OPAQUE, "name": TOOL, "args": dict, "ttl_ms": range(1, 30001), "turn?": ID},
}
TYPES = {"D": EITHER | FROM_DEVICE, "S": EITHER | FROM_SERVER}
GATES = {"silence": "silence", "cue": "expressions", "call": "tools"}
GATES |= {"capabilities": "tools", "result": "tools"}
GATES |= {"notify departure": "schedule", "notify job_done": "jobs"}


def malformed(rule: str) -> NoReturn:
    raise Outcome("fatal", rule, "invalid_control", 1002)


def _members(pairs: list[tuple[str, Any]]) -> Message:
    if len({name for name, _ in pairs}) != len(pairs):
        malformed("ENV-3")
    return dict(pairs)


def _finite(literal: str) -> float:
    value = float(literal)
    if value in (float("inf"), float("-inf")):
        malformed("ENV-3")
    return value


def _integer(literal: str) -> float:
    _finite(literal)
    return -0.0 if literal == "-0" else int(literal)


def _check_bounds(value: Any, depth: int) -> None:
    within = True
    if isinstance(value, str):
        try:
            within = len(value.encode()) <= STRING_LIMIT
        except UnicodeEncodeError:  # An escaped lone surrogate has no UTF-8 form.
            malformed("ENV-3")
    elif isinstance(value, dict | list):
        within = depth <= DEPTH_LIMIT and (isinstance(value, dict) or len(value) <= ARRAY_LIMIT)
    fatal_unless(within, "ENV-1", "too_large", 1009)
    if isinstance(value, dict | list):
        for item in [*value, *value.values()] if isinstance(value, dict) else value:
            _check_bounds(item, depth + 1)


def parse_text(raw: bytes) -> Message:
    fatal_unless(len(raw) <= TEXT_LIMIT, "ENV-1", "too_large", 1009)
    try:
        message = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_members,
            parse_float=_finite,
            parse_int=_integer,
            parse_constant=lambda _: malformed("ENV-3"),
        )
    except UnicodeDecodeError:
        raise Outcome("fatal", "ENV-2", "invalid_control", 1007) from None
    except ValueError:
        malformed("ENV-3")
    except RecursionError:
        raise Outcome("fatal", "ENV-1", "too_large", 1009) from None
    _check_bounds(message, 1)
    if not isinstance(message, dict):
        malformed("ENV-3")
    return message


def _matches(value: Any, expected: Any) -> bool:
    if isinstance(expected, range):
        return type(value) is int and value in expected
    if isinstance(expected, tuple):
        return isinstance(value, str) and value in expected
    if isinstance(expected, set):
        return type(value) is int and value in expected
    if isinstance(expected, re.Pattern):
        return isinstance(value, str) and expected.fullmatch(value) is not None
    if isinstance(expected, dict):
        return isinstance(value, dict) and _fits(value, expected)
    if isinstance(expected, Numbers):
        known = isinstance(value, dict) and value.keys() <= expected.ranges.keys()
        return known and all(_matches(value[key], expected.ranges[key]) for key in value)
    if isinstance(expected, Items):
        if not isinstance(value, list) or not all(_matches(x, expected.rule) for x in value):
            return False
        distinct = {item["id"] if isinstance(item, dict) else item for item in value}
        return expected.least <= len(value) <= expected.most and len(distinct) == len(value)
    return type(value) is expected


def _fits(value: Message, fields: Message) -> bool:
    for name, expected in fields.items():
        key = name.removesuffix(OPTIONAL)
        if (key in value or key == name) and not _matches(value.get(key), expected):
            return False
    return True


def check_control(m: Message, sender: str, sid: str, caps: tuple[str, ...]) -> Message:
    """Validate one control and return its declared members. Nothing else reaches the endpoint."""
    kind = m.get("type")
    fields = TYPES[sender].get(kind) if isinstance(kind, str) else None
    if type(m.get("v")) is not int or fields is None:
        malformed("ENV-4")
    fatal_unless(m["v"] == 1, "NEG-2", "unsupported_profile")
    if kind in {"health", "timing"}:
        name = "counters" if kind == "health" else "marks"
        fatal_unless(_matches(m.get(name), fields[name]), "ENV-6")
    fatal_unless(_fits(m, fields), "ENV-4")
    if kind == "cancelled":
        report = {"playback_stream", "played"} & m.keys()
        fatal_unless(not report or (sender == "D" and len(report) == 2), "FEN-3")
    if kind == "error":
        codes = FATAL_CODES if m["fatal"] else RECOVERABLE_CODES
        fatal_unless(m["code"] in codes and ("turn" in m or "stream" not in m), "ENV-4")
    if sid and kind not in {"hello", "hello_ack"}:
        # A device that refuses the acknowledgement does not adopt its sid (ERR-1).
        refusal = sender == "D" and kind == "error" and m["fatal"] and "sid" not in m
        fatal_unless(refusal or m.get("sid") == sid, "ENV-4")
        gate = GATES.get(f"notify {m['kind']}" if kind == "notify" else str(kind))
        fatal_unless(gate is None or gate in caps, "ENV-5")
    declared = {"type", "v", *(name.removesuffix(OPTIONAL) for name in fields)}
    return {name: value for name, value in m.items() if name in declared}


# Opus packet inspection, RFC 6716 section 3. Durations are in units of 0.1 ms.


def frame_tenths(toc: int) -> int:
    config = toc >> 3
    if config < 12:
        return (100, 200, 400, 600)[config % 4]
    return (100, 200)[config % 2] if config < 16 else (25, 50, 100, 200)[config % 4]


def _length(data: bytes) -> tuple[int, bytes]:
    """Decode one frame length of one or two bytes."""
    if not data or (data[0] >= 252 and len(data) < 2):
        raise ValueError("truncated frame length")
    return (data[0], data[1:]) if data[0] < 252 else (data[0] + 4 * data[1], data[2:])


def _split_many(body: bytes) -> list[int]:
    """Frame sizes of a code 3 packet: count byte, optional padding, equal or listed lengths."""
    if not body or not body[0] & 63:
        raise ValueError("missing frame count")
    count, body, variable, padded = body[0] & 63, body[1:], body[0] & 0x80, body[0] & 0x40
    padding = 0
    while padded:
        if not body:
            raise ValueError("truncated padding")
        padding, padded, body = padding + min(body[0], 254), body[0] == 255, body[1:]
    sizes: list[int] = []
    for _ in range(count - 1 if variable else 0):
        size, body = _length(body)
        sizes.append(size)
    rest = len(body) - padding - sum(sizes)
    if variable:
        return [*sizes, rest]
    if rest % count:
        raise ValueError("unequal frames")
    return [rest // count] * count


def inspect_opus(packet: bytes) -> tuple[bool, int]:
    """Return (stereo, total duration in 0.1 ms) or raise ValueError for a malformed packet."""
    toc, body = packet[0], packet[1:]
    match toc & 3:
        case 0:
            sizes = [len(body)]
        case 1:
            if len(body) % 2:
                raise ValueError("unequal frames")
            sizes = [len(body) // 2] * 2
        case 2:
            first, rest = _length(body)
            sizes = [first, len(rest) - first]
        case _:
            sizes = _split_many(body)
    total = len(sizes) * frame_tenths(toc)
    if min(sizes) < 0 or max(sizes) > 1275 or total > 1200:
        raise ValueError("frame sizes")
    return bool(toc & 4), total


def decode_media(raw: bytes, way: str, frame_ms: int, max_payload: int) -> Message:
    """Size and header checks only. The endpoint asks for `well_formed` after stream lookup."""
    fatal_unless(len(raw) <= HEADER + max_payload, "ENV-1", "too_large", 1009)
    whole = len(raw) >= HEADER and raw[0] == 1 and raw[1] in (0, 1) and raw[2:4] == b"\0\0"
    fatal_unless(whole, "MED-1", "invalid_media")
    stream, seq, sample = (int.from_bytes(raw[at : at + 4], "big") for at in (4, 8, 12))
    m = {"type": "media", "stream": stream, "seq": seq, "sample": sample, "final": raw[1] == 1}
    samples = frame_ms * RATE[way] // 1000
    return m | {"payload": raw[HEADER:].hex(), "samples": samples}


def well_formed(payload: bytes, frame_ms: int) -> bool:
    try:
        stereo, tenths = inspect_opus(payload)
    except (ValueError, IndexError):
        return False
    return not stereo and tenths == frame_ms * 10


# Admission before the upgrade


def admit(given: Message, request: Message) -> tuple[int, str]:
    """HTTP status and deciding rule. Checks run in the order of rule ADM-1."""
    route = f"{request['method']} {request['path'].partition('?')[0]}"
    socket = {"device": "GET /mikrobi/v1/", "demo": "GET /mikrobi/v1/demo/"}[given["listener"]]
    grant_route = given["listener"] == "demo" and route == "POST /mikrobi/v1/demo/session"
    if route != socket and not grant_route:
        return 404, "ADM-1"
    if "?" in request["path"]:
        return 400, "ADM-1"
    headers = request["headers"]
    if not grant_route:
        offered = headers.get("sec-websocket-protocol", "").split(", ")
        if headers.get("upgrade") != "websocket" or "mikrobi.v1" not in offered:
            return 426, "ADM-1"
    if given["listener"] == "demo":
        return _admit_demo(given, request, grant_route)
    scheme, _, token = headers.get("authorization", "").partition(" ")
    known = given["credentials"].get(token) if scheme == "Bearer" else None
    now = given["now_ms"]
    if known is None or known.get("revoked") or not known["from_ms"] <= now < known["until_ms"]:
        return 401, "ADM-2"
    if known["profile"] not in given["profiles"]:
        return 403, "ADM-3"
    if known.get("bindings", 1) != 1:
        return 409, "ADM-5"
    return (101, "ADM-5") if given.get("free_slots", 1) else (503, "ADM-5")


def _admit_demo(given: Message, request: Message, grant_route: bool) -> tuple[int, str]:
    headers = request["headers"]
    if headers.get("origin") != given["origin"]:
        return 403, "ADM-4"
    if grant_route:
        return (204 if request.get("challenge_passed") else 403), "ADM-4"
    name, _, grant = headers.get("cookie", "").partition("=")
    known = given["grants"].get(grant) if name == "mikrobi_demo" else None
    if known is None or known["used"] or given["now_ms"] >= known["until_ms"]:
        return 401, "ADM-4"
    known["used"] = True
    return (101, "ADM-5") if given.get("free_slots", 1) else (503, "ADM-5")
