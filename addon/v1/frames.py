"""RFC 6455 framing for the server's side of one v1 socket. No extension, no I/O.

`Frames.next()` gives one complete message or control frame at a time, so that the owner
decides how much is taken out of the buffer. Text stays undecoded.
"""

from enum import IntEnum

from mikrobi.adapters.v1.control import MAX_TEXT, ControlError


class Op(IntEnum):
    CONTINUATION = 0
    TEXT = 1
    BINARY = 2
    CLOSE = 8
    PING = 9
    PONG = 10


OPCODES = frozenset(Op)
MAX_CONTROL = 125


def encode(op: Op, payload: bytes) -> bytes:
    """One final, unmasked frame."""
    size = len(payload)
    if size < 126:
        return bytes((0x80 | op, size)) + payload
    if size > 0xFFFF:
        raise ValueError("no v1 message is this long")
    return bytes((0x80 | op, 126)) + size.to_bytes(2) + payload


class Frames:
    """Pre: a client's bytes in order. Post: a violation raises ControlError and is final.

    Inv: a message above the text cap is refused by its header, before its payload is kept.
    """

    def __init__(self) -> None:
        self._raw = bytearray()
        self._kind: Op | None = None  # Of the message whose fragments are being joined.
        self._parts = bytearray()

    @property
    def buffered(self) -> int:
        return len(self._raw) + len(self._parts)

    def feed(self, data: bytes) -> None:
        self._raw += data

    def next(self) -> tuple[Op, bytes] | None:
        """The next complete message or control frame. None: more bytes are needed."""
        while (frame := self._frame()) is not None:
            final, op, payload = frame
            if op >= Op.CLOSE:
                return op, payload
            if (op is Op.CONTINUATION) is (self._kind is None):
                raise ControlError()
            self._parts += payload
            self._kind = op if self._kind is None else self._kind
            if final:
                message = self._kind, bytes(self._parts)
                self._kind = None
                self._parts.clear()
                return message
        return None

    def _frame(self) -> tuple[bool, Op, bytes] | None:
        raw = self._raw
        if len(raw) < 2:
            return None
        first, second = raw[0], raw[1]
        # A client masks every frame, and nobody negotiated a reserved bit.
        if first & 0x70 or first & 0x0F not in OPCODES or not second & 0x80:
            raise ControlError()
        final, op, size = bool(first & 0x80), Op(first & 0x0F), second & 0x7F
        if op >= Op.CLOSE and (size > MAX_CONTROL or not final):
            raise ControlError()
        start = 2 + {126: 2, 127: 8}.get(size, 0)
        if len(raw) < start:
            return None
        if start > 2:
            size = int.from_bytes(raw[2:start])
            if size < (126 if start == 4 else 0x10000):
                raise ControlError()
        if op < Op.CLOSE and size > MAX_TEXT - len(self._parts):
            raise ControlError("too_large", 1009)
        end = start + 4 + size
        if len(raw) < end:
            return None
        payload = _unmask(raw[start : start + 4], raw[start + 4 : end])
        del raw[:end]
        return final, op, payload


def _unmask(mask: bytearray, payload: bytearray) -> bytes:
    size = len(payload)
    key = (mask * (size // 4 + 1))[:size]
    return (int.from_bytes(payload) ^ int.from_bytes(key)).to_bytes(size)
