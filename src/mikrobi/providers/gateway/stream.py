"""One bounded SSE decoder per HTTP reply.

Pre: feed bytes in order, never across attempts. Dispatch only blank-line
terminated events. Data lines in one event join with LF. Bound the pending
event and the entire stream even for comments and unterminated lines.

Inv: a single choice accumulates UTF-8 text and indexed function fragments.
A JSON-looking prefix is never proof of completion. The very first event may
have no choice, because some gateways report on the prompt first. After finish
only one optional usage event and the end sentinel are legal. That event has no
choice or one that says nothing. Malformed, truncated and empty replies fail
closed. Never reuse a decoder after failure or end.

Post: release all calls together or none. Each has a unique ID, an offered
name and exactly one complete, unambiguous JSON object. raw is the exact
received text of that object, because parsing loses forms such as -0 that an
effect must refuse. No execution here.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from json import dumps, loads


@dataclass(frozen=True, slots=True, repr=False)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, object]
    raw: str


EVENT_BYTES = 16_384
STREAM_BYTES = 1_048_576
TEXT_BYTES = 8192
ARGUMENT_BYTES = 4096
MAX_CALLS = 4
ATTEMPT_UNITS = 12_288
MAX_TOKENS = 1024
# A tale of four minutes has about 2,200 characters and 1,000 tokens. The rest is for a model
# that writes more than it was asked to.
TALE_TOKENS = 2048
TALE_UNITS = ATTEMPT_UNITS - MAX_TOKENS + TALE_TOKENS


class Events:
    def __init__(self) -> None:
        self._line = bytearray()
        self._data: list[str] = []
        self._cr = self._pending_end = False
        self._first = True
        self._size = self._total = 0

    def feed(self, chunk: bytes, *, eof: bool = False) -> Iterable[str]:
        """Count wire bytes before decoding. A split LF belongs to the preceding CR."""
        self._total += len(chunk)
        if self._total > STREAM_BYTES:
            raise ValueError
        if not chunk and not eof:
            return
        if self._cr:
            if chunk.startswith(b"\n"):
                if self._size:
                    self._count(1)
                chunk = chunk[1:]
            elif self._size == EVENT_BYTES and self._pending_end:
                yield from self._end()
        self._cr = chunk.endswith(b"\r")
        self._pending_end = False
        remaining = len(chunk)
        for line in chunk.splitlines(keepends=True):
            remaining -= len(line)
            self._count(len(line))
            self._line.extend(line)
            if not line.endswith((b"\n", b"\r")):
                continue
            text = self._line.decode("utf-8-sig" if self._first else "utf-8").rstrip("\r\n")
            self._first = False
            self._line.clear()
            if not text:
                # At the cap alone, a possible LF changes acceptance. Delay publication.
                if self._size == EVENT_BYTES and line == b"\r" and not remaining and not eof:
                    self._pending_end = True
                else:
                    yield from self._end()
            else:
                self._field(text)

    def _count(self, size: int) -> None:
        self._size += size
        if self._size > EVENT_BYTES:
            raise ValueError

    def _end(self) -> Iterable[str]:
        self._size = 0
        if self._data:
            yield "\n".join(self._data)
            self._data.clear()

    def _field(self, line: str) -> None:
        field, _, value = line.partition(":")
        if field == "data":
            self._data.append(value.removeprefix(" "))
        elif field == "event" and value.strip() == "error":
            raise ValueError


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


def _tokens(value: object, units: int) -> int:
    if type(value) is not int or not 0 <= value <= units:
        raise ValueError
    return value


def _usage(value: object, limit: int) -> int:
    """The units to charge. Without the output count nothing shows that its limit was kept, and
    output costs most, so such a report costs the whole reserve."""
    if not isinstance(value, dict):
        raise ValueError
    units = ATTEMPT_UNITS - MAX_TOKENS + limit
    total = _tokens(value["total_tokens"], units)
    if not total:
        raise ValueError
    if "prompt_tokens" in value or "completion_tokens" in value:
        output = _tokens(value["completion_tokens"], units)
        if output > limit or _tokens(value["prompt_tokens"], units) + output != total:
            raise ValueError
        return total
    return units


def _says_nothing(choices: object) -> bool:
    """No choice, or the one empty choice that some gateways repeat beside the usage."""
    if choices == []:
        return True
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return False
    choice = {"finish_reason": None, **choices[0]}
    return type(choice.get("index")) is int and choice == {
        "index": 0,
        "delta": {},
        "finish_reason": None,
    }


@dataclass(slots=True, repr=False)
class _Call:
    id: str
    name: str
    arguments: str = ""


class Reply:
    """`tale` allows TALE_TOKENS, and a tale that reaches them ends there. Another reply fails."""

    def __init__(self, offered: set[str], *, tale: bool = False) -> None:
        self._offered = offered
        self._limit = TALE_TOKENS if tale else MAX_TOKENS
        self._ends = ("stop", "length") if tale else ("stop",)
        self._calls: dict[int, _Call] = {}
        self._arguments = self._text = 0
        self._nonempty = self._begun = self._finished = False
        self.usage: int | None = None

    def accept(self, data: str) -> str:
        """Consume one JSON event. Only text can escape before the sentinel."""
        event = _object(data)
        choices = event["choices"]
        if "error" in event or self.usage is not None:
            raise ValueError
        first, self._begun = not self._begun, True
        if self._finished:
            if not _says_nothing(choices):
                raise ValueError
            self.usage = _usage(event["usage"], self._limit)
            return ""
        if first and choices == [] and event.get("usage") is None:
            return ""
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ValueError
        choice = choices[0]
        if type(choice["index"]) is not int or choice["index"] != 0:
            raise ValueError
        text = self._delta(choice["delta"])
        reason = choice.get("finish_reason")
        if reason is not None:
            if reason not in (("tool_calls",) if self._calls else self._ends):
                raise ValueError
            self._finished = True
        if event.get("usage") is not None:
            if not self._finished:
                raise ValueError
            self.usage = _usage(event["usage"], self._limit)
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
        else:
            # Compatible servers may repeat or blank the opening fields. Never change them.
            call = self._calls[index]
            if (
                fragment.get("type") not in (None, "", "function")
                or fragment.get("id") not in (None, "", call.id)
                or function.get("name") not in (None, "", call.name)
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
        return tuple(ToolCall(c.id, c.name, _object(c.arguments), c.arguments) for c in ordered)
