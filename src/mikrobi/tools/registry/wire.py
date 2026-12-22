"""Base method refinement for services-v1.0. Preserve numeric spelling until validation."""

from json import dumps, loads
from math import isfinite

from .types import Call, Code, Result, Status, Volume

type Object = dict[str, object]


def opaque(value: object) -> bool:
    return (
        type(value) is str
        and 1 <= len(value) <= 64
        and value.isascii()
        and all(c.isalnum() or c in "_-" for c in value)
    )


def _unique(items: list[tuple[str, object]]) -> Object:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def _integer(token: str) -> int | float:
    # Preserve -0 as a non-integer, even in optional fields.
    return int(token) if token != "-0" else -0.0


def _bounded(value: object, depth: int) -> bool:
    if isinstance(value, dict):
        return depth <= 8 and all(
            _bounded(k, depth + 1) and _bounded(v, depth + 1) for k, v in value.items()
        )
    if isinstance(value, list):
        return depth <= 8 and len(value) <= 64 and all(_bounded(v, depth + 1) for v in value)
    if isinstance(value, str):
        return len(value.encode()) <= 2048
    return not isinstance(value, int | float) or isfinite(value)


def _object(raw: bytes) -> Object | None:
    if type(raw) is not bytes or len(raw) > 8192:
        return None
    try:
        value = loads(raw.decode(), object_pairs_hook=_unique, parse_int=_integer)
        if isinstance(value, dict) and _bounded(value, 1):
            return value
    except (ValueError, RecursionError, OverflowError):
        pass
    return None


def _level(args: object) -> int | None:
    if isinstance(args, dict) and args.keys() == {"level"}:
        level = args["level"]
        if type(level) is int and 0 <= level <= 100:
            return level
    return None


def proposal(name: str, raw: bytes) -> Status | Volume | None:
    args = _object(raw)
    if name == "status" and args == {}:
        return Status()
    if name == "volume" and (level := _level(args)) is not None:
        return Volume(level)
    return None


def completion(call: Call, raw: bytes) -> Result | None:
    """Only session-level, matching terminal answers can settle the bound worker."""
    obj = _object(raw)
    if (
        not obj
        or obj.get("type") != "result"
        or type(obj.get("v")) is not int
        or obj["v"] != 1
        or obj.get("sid") != call.sid
        or obj.get("id") != call.id
        or "turn" in obj
    ):
        return None
    status, data = obj.get("status"), obj.get("data")
    if status == "failed" and "data" not in obj:
        return Result(Code.FAILED)
    if status == "ok" and (level := _level(data)) is not None:
        return Result(Code.OK, level=level)
    if isinstance(call.method, Volume):
        if status == "ok" and ("data" not in obj or data == {}):
            return Result(Code.OK, empty_data=data == {})
        if status == "unknown" and "data" not in obj:
            return Result(Code.UNKNOWN)
        if status == "accepted" and isinstance(data, dict) and data.keys() == {"job_id"}:
            job = data["job_id"]
            if isinstance(job, str) and opaque(job):
                return Result(Code.ACCEPTED, job_id=job)
    return None


def encode_call(call: Call) -> bytes:
    method = call.method
    args = {"level": method.level} if isinstance(method, Volume) else {}
    return dumps(
        dict(
            type="call",
            v=1,
            sid=call.sid,
            id=call.id,
            name=method.name,
            args=args,
            ttl_ms=call.ttl_ms,
        )
    ).encode()


def encode_result(result: Result, sid: str, identifier: str) -> bytes:
    obj: Object = dict(type="result", v=1, sid=sid, id=identifier, status=result.status)
    if result.level is not None:
        obj["data"] = {"level": result.level}
    elif result.job_id is not None:
        obj["data"] = {"job_id": result.job_id}
    elif result.empty_data:
        obj["data"] = {}
    return dumps(obj).encode()
