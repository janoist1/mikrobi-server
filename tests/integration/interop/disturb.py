"""Plans that change exactly one message on its way."""

import json
from collections.abc import Callable
from dataclasses import dataclass

from tests.integration.interop.relay import Call, Frames, Plan
from tests.integration.v1.robot import BINARY, TEXT
from tests.pr_005.model import Message

type Change = Callable[[Call, int, bytes], Frames]


@dataclass
class Once(Plan):
    """Change the message number `nth` of this kind from `sender`, on the first connection only."""

    sender: str
    kind: str
    change: Change
    nth: int = 0
    done: bool = False

    async def pass_on(self, call: Call, sender: str, m: Message, op: int, payload: bytes) -> Frames:
        if self.done or sender != self.sender or m["type"] != self.kind:
            return [(op, payload)]
        self.nth -= 1
        if self.nth >= 0:
            return [(op, payload)]
        self.done = True
        return self.change(call, op, payload)


def text(raw: bytes) -> Change:
    """This text in place of the message."""
    return lambda call, op, payload: [(TEXT, raw)]


def fields(**values: object) -> Change:
    """The control with other values."""
    return lambda call, op, payload: [(op, json.dumps(json.loads(payload) | values).encode())]


def patched(at: int, *values: int) -> Change:
    """The media message with other bytes from `at`. Its header has 16 bytes."""
    return lambda call, op, payload: [
        (op, payload[:at] + bytes(values) + payload[at + len(values) :])
    ]


def cut(size: int) -> Change:
    return lambda call, op, payload: [(op, payload[:size])]


def grown(size: int) -> Change:
    return lambda call, op, payload: [(op, payload.ljust(size, b"\0"))]


def shifted(at: int, by: int) -> Change:
    """The media message with another number in the four bytes from `at`."""

    def change(call: Call, op: int, payload: bytes) -> Frames:
        value = int.from_bytes(payload[at : at + 4]) + by
        return [(op, payload[:at] + value.to_bytes(4) + payload[at + 4 :])]

    return change


def dropped(call: Call, op: int, payload: bytes) -> Frames:
    return []


def repeated(sender: str, kind: str) -> Change:
    """The message, and behind it a copy of the first one of this kind."""

    def change(call: Call, op: int, payload: bytes) -> Frames:
        return [(op, payload), again(call, sender, kind)]

    return change


def again(call: Call, sender: str, kind: str) -> tuple[int, bytes]:
    """The first message of this kind as its sender sent it."""
    m = call.sent(sender, kind)[0]
    if kind != "media":
        return TEXT, json.dumps(m).encode()
    head = bytes([1, m["final"], 0, 0])
    for name in ("stream", "seq", "sample"):
        head += int(m[name]).to_bytes(4)
    return BINARY, head + bytes.fromhex(m["payload"])
