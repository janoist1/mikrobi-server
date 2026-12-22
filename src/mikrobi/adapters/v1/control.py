"""Shared v1 text framing. Callers validate only declared fields after parsing."""

from json import loads
from math import isfinite

MAX_TEXT = 8192


class ControlError(Exception):
    """Fixed ERR-1 diagnostics. No wire data or decoder exception in the error."""

    def __init__(self, code: str = "invalid_control", close: int = 1002) -> None:
        super().__init__(code)
        self.code = code
        self.close = close


def uint(value: object, maximum: int = 0xFFFFFFFF) -> int:
    """Unsigned digits only. Excludes booleans and all float spellings including -0."""
    if type(value) is not int or not 0 <= value <= maximum:
        raise ControlError()
    return value


def identifier(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not value.isascii():
        raise ControlError()
    if not all(c.isalnum() or c in "-_" for c in value):
        raise ControlError()
    return value


def _members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ControlError()
    return result


def _integer(token: str) -> int | float:
    # Preserve the distinction from zero for ENV-4, including inside arrays.
    return -0.0 if token == "-0" else int(token)


def _check_depth(text: str) -> None:
    """Bound the decoder stack before loads. Only unquoted delimiters count."""
    depth = 0
    quoted = escaped = False
    for char in text:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char in "[{":
            depth += 1
            if depth > 8:
                raise ControlError("too_large", 1009)
        elif not quoted and char in "]}":
            depth -= 1


def _bounds(value: object) -> None:
    if isinstance(value, str):
        if len(value.encode()) > 2048:
            raise ControlError("too_large", 1009)
    elif isinstance(value, list | dict):
        if isinstance(value, list) and len(value) > 64:
            raise ControlError("too_large", 1009)
        for item in value:
            _bounds(item)
        if isinstance(value, dict):
            for item in value.values():
                _bounds(item)
    elif isinstance(value, int | float) and not isfinite(value):
        raise ControlError()


def parse_control(raw: str | bytes) -> dict[str, object]:
    """Pre: one reassembled text frame. Post: ENV-1 through ENV-3, including extras.

    Always decode UTF-8 explicitly. json.loads(bytes) also accepts UTF-16/32.
    The input cap bounds decoder memory even before the container checks.
    """
    if len(raw) > MAX_TEXT:
        raise ControlError("too_large", 1009)
    try:
        text = raw.decode() if isinstance(raw, bytes) else raw
        if len(text.encode()) > MAX_TEXT:
            raise ControlError("too_large", 1009)
        _check_depth(text)
        obj = loads(text, object_pairs_hook=_members, parse_int=_integer)
        if not isinstance(obj, dict):
            raise ControlError()
        _bounds(obj)
        return obj
    except UnicodeDecodeError:
        error = ControlError("invalid_control", 1007)
    except (ValueError, OverflowError):
        # Includes escaped lone surrogates, very long integers and double overflow.
        error = ControlError()
    raise error
