"""JSON text of calls and results. Number spelling is checked before conversion loses it."""

from collections.abc import Callable
from json import dumps, loads

type Object = dict[str, object]

UINT32 = 0xFFFFFFFF
FRAME_BYTES = 8192
# Leaves room for the longest call envelope. Canonical text is never longer than its source.
ARGS_BYTES = FRAME_BYTES - 512


def opaque(value: object) -> bool:
    return (
        type(value) is str
        and 1 <= len(value) <= 64
        and value.isascii()
        and all(c.isalnum() or c in "_-" for c in value)
    )


def canonical(value: Object) -> str:
    """Equal text means equal by type and value, whatever the member order."""
    return dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _unique(items: list[tuple[str, object]]) -> Object:
    members = dict(items)
    if len(members) != len(items):
        raise ValueError
    return members


def _refuse(token: str) -> object:
    raise ValueError


def _digits(token: str) -> int:
    if not token.isdigit() or int(token) > UINT32:
        raise ValueError
    return int(token)


def _integer(token: str) -> int | float:
    return -0.0 if token == "-0" else int(token)


def _object(
    raw: str, limit: int, integer: Callable[[str], object], other: Callable[[str], object]
) -> Object | None:
    try:
        if len(raw.encode()) > limit:
            return None
        value = loads(
            raw,
            object_pairs_hook=_unique,
            parse_int=integer,
            parse_float=other,
            parse_constant=_refuse,
        )
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _bounded(value: object, depth: int) -> bool:
    """ENV string, array and depth limits. A lone surrogate has no UTF-8 form."""
    if isinstance(value, str):
        try:
            return len(value.encode()) <= 2048
        except ValueError:
            return False
    if isinstance(value, list):
        return depth <= 8 and len(value) <= 64 and all(_bounded(v, depth + 1) for v in value)
    if isinstance(value, dict):
        return depth <= 8 and all(_bounded(v, depth + 1) for pair in value.items() for v in pair)
    return True


def parse_args(raw: str) -> Object | None:
    """Every number anywhere must be a digit-only uint32. The object is a member of the call."""
    args = _object(raw, ARGS_BYTES, _digits, _refuse)
    return args if args is not None and _bounded(args, 2) else None


def parse_result(raw: str) -> Object | None:
    """The common envelope. Members without a meaning here, `turn` included, are not read."""
    answer = _object(raw, FRAME_BYTES, _integer, float)
    if answer is None or answer.get("type") != "result" or not opaque(answer.get("id")):
        return None
    return answer if type(answer.get("v")) is int and answer["v"] == 1 else None


def encode_call(sid: str, identifier: str, name: str, args: str, ttl_ms: int) -> str:
    call: Object = dict(type="call", v=1, sid=sid, id=identifier, name=name)
    return canonical(call | dict(args=loads(args), ttl_ms=ttl_ms))
