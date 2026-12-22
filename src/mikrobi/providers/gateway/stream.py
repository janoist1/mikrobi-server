"""One bounded SSE decoder per HTTP reply.

Pre: feed bytes in order, never across attempts. Dispatch only blank-line
terminated events. Data lines in one event join with LF. Bound the pending
event and the entire stream even for comments and unterminated lines.

Inv: a single choice accumulates UTF-8 text and indexed function fragments.
A JSON-looking prefix is never proof of completion. After finish only one
optional usage event and the end sentinel are legal. Malformed, truncated
and empty replies fail closed. Never reuse a decoder after failure or end.

Post: release all calls together or none. Each has a unique ID, an offered
name and exactly one complete, unambiguous JSON object. No execution here.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from json import dumps, loads


@dataclass(frozen=True, slots=True, repr=False)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, object]


EVENT_BYTES = 16_384
STREAM_BYTES = 524_288
TEXT_BYTES = 8192
ARGUMENT_BYTES = 4096
MAX_CALLS = 4
ATTEMPT_UNITS = 8192
MAX_TOKENS = 1024


class Events:
    def __init__(self) -> None:
        self._line = bytearray()
        self._data: list[str] = []
        self._cr = False
        self._first = True
        self._size = self._total = 0

    def feed(self, chunk: bytes) -> Iterable[str]:
        self._total += len(chunk)
        if self._total > STREAM_BYTES:
            raise ValueError
        if not chunk:
            return
        # A CR ends its line immediately. Its optional LF may arrive on the next read.
        if self._cr:
            chunk = chunk.removeprefix(b"\n")
        self._cr = chunk.endswith(b"\r")
        lines = chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
        pending = lines.pop()
        for part in lines:
            self._append(part, terminated=True)
            line = self._line.decode("utf-8-sig" if self._first else "utf-8")
            self._first = False
            self._line.clear()
            if not line:
                self._size = 0
                if self._data:
                    yield "\n".join(self._data)
                    self._data.clear()
                continue
            field, _, value = line.partition(":")
            if field == "data":
                self._data.append(value.removeprefix(" "))
            elif field == "event" and value.strip() == "error":
                raise ValueError
        self._append(pending, terminated=False)

    def _append(self, part: bytes, *, terminated: bool) -> None:
        self._size += len(part) + int(terminated)
        if self._size > EVENT_BYTES:
            raise ValueError
        self._line.extend(part)


def _unique(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _object(source: str) -> dict[str, object]:
    value = loads(source, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError
    # Reject non-finite numbers (including exponent overflow) and lone surrogates.
    dumps(value, allow_nan=False, ensure_ascii=False).encode()
    return value


def _tokens(value: object) -> int:
    if type(value) is not int or not 0 <= value <= ATTEMPT_UNITS:
        raise ValueError
    return value


def _usage(value: object) -> int:
    if not isinstance(value, dict):
        raise ValueError
    total = _tokens(value["total_tokens"])
    if not total:
        raise ValueError
    if "prompt_tokens" in value or "completion_tokens" in value:
        output = _tokens(value["completion_tokens"])
        if output > MAX_TOKENS or _tokens(value["prompt_tokens"]) + output != total:
            raise ValueError
    return total


@dataclass(slots=True, repr=False)
class _Call:
    id: str
    name: str
    arguments: str = ""


class Reply:
    def __init__(self, offered: set[str]) -> None:
        self._offered = offered
        self._calls: dict[int, _Call] = {}
        self._arguments = self._text = 0
        self._nonempty = self._finished = False
        self.usage: int | None = None

    def accept(self, data: str) -> str:
        """Consume one JSON event. Only text can escape before the sentinel."""
        event = _object(data)
        choices = event["choices"]
        if "error" in event or self.usage is not None:
            raise ValueError
        if self._finished:
            if choices != []:
                raise ValueError
            self.usage = _usage(event["usage"])
            return ""
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ValueError
        choice = choices[0]
        if type(choice["index"]) is not int or choice["index"] != 0:
            raise ValueError
        text = self._delta(choice["delta"])
        reason = choice.get("finish_reason")
        if reason is not None:
            if reason != ("tool_calls" if self._calls else "stop"):
                raise ValueError
            self._finished = True
        if event.get("usage") is not None:
            if not self._finished:
                raise ValueError
            self.usage = _usage(event["usage"])
        return text

    def _delta(self, delta: object) -> str:
        if not isinstance(delta, dict) or delta.get("function_call") is not None:
            raise ValueError
        text = delta.get("content")
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise ValueError
        self._text += len(text.encode())
        if self._text > TEXT_BYTES:
            raise ValueError
        self._nonempty |= bool(text.strip())
        fragments = delta.get("tool_calls")
        if fragments is not None:
            if not isinstance(fragments, list) or len(fragments) > MAX_CALLS:
                raise ValueError
            for fragment in fragments:
                self._append(fragment)
        return text

    def _append(self, fragment: object) -> None:
        if not isinstance(fragment, dict):
            raise ValueError
        index = fragment["index"]
        function = fragment["function"]
        if type(index) is not int or not 0 <= index < MAX_CALLS or not isinstance(function, dict):
            raise ValueError
        if index not in self._calls:
            identifier, name = fragment["id"], function["name"]
            if (
                fragment["type"] != "function"
                or not isinstance(identifier, str)
                or not identifier.strip()
                or len(identifier.encode()) > 128
                or name not in self._offered
                or any(c.id == identifier for c in self._calls.values())
            ):
                raise ValueError
            self._calls[index] = _Call(identifier, name)
        elif any(
            v is not None for v in (fragment.get("id"), fragment.get("type"), function.get("name"))
        ):
            raise ValueError
        part = function.get("arguments", "")
        if not isinstance(part, str):
            raise ValueError
        self._arguments += len(part.encode())
        if self._arguments > ARGUMENT_BYTES:
            raise ValueError
        self._calls[index].arguments += part

    def finish(self) -> tuple[ToolCall, ...]:
        """Called only on [DONE], never EOF."""
        if not self._finished or not (self._nonempty or self._calls):
            raise ValueError
        ordered = [self._calls[i] for i in range(len(self._calls))]
        return tuple(ToolCall(c.id, c.name, _object(c.arguments)) for c in ordered)
