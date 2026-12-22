"""Frames between the session process and the contained recognizer.

One byte of tag, four bytes of length, then the body. Audio is raw. Text is JSON.
The child answers each audio frame with TAKEN
once the SDK owns it, so socket buffers never hold more than one chunk.
"""

from enum import Enum
from json import dumps, loads

from mikrobi.providers.asr.ports import Event, Kind

HEADER_BYTES = 5
MAX_BODY = 256 * 1024


class Tag(Enum):
    BEGIN = b"B"
    AUDIO = b"A"
    END = b"E"
    TAKEN = b"T"
    EVENT = b"V"


def pack(tag: Tag, body: bytes = b"") -> bytes:
    if len(body) > MAX_BODY:
        raise ValueError("oversized frame")
    return tag.value + len(body).to_bytes(4, "big") + body


def parse_header(header: bytes) -> tuple[Tag, int]:
    size = int.from_bytes(header[1:], "big")
    if len(header) != HEADER_BYTES or size > MAX_BODY:
        raise ValueError("invalid frame")
    return Tag(header[:1]), size


def pack_begin(key: str, region: str, phrases: tuple[str, ...]) -> bytes:
    return pack(Tag.BEGIN, dumps([key, region, phrases]).encode())


def parse_begin(body: bytes) -> tuple[str, str, tuple[str, ...]]:
    key, region, phrases = loads(body)
    return key, region, tuple(phrases)


def pack_event(event: Event) -> bytes:
    return pack(Tag.EVENT, dumps([event.kind.value, event.text, event.covered_us]).encode())


def parse_event(body: bytes) -> Event:
    kind, text, covered = loads(body)
    if type(text) is not str or type(covered) is not int:
        raise ValueError("invalid event")
    return Event(Kind(kind), text, covered)
