"""The 16-byte media header (MED-1). No stream state."""

from dataclasses import dataclass

from mikrobi.media.codec.opus import Format, inspect_packet

HEADER_BYTES = 16
UINT32 = (1 << 32) - 1


class MediaError(ValueError):
    """Fatal protocol error (ERR-1). Diagnostics never carry wire data."""

    def __init__(self, code: str = "invalid_control") -> None:
        super().__init__(code)
        self.code = code
        self.close = 1009 if code == "too_large" else 1002


class MediaGap(Exception):
    """MED-4. The turn is cancelled and the session stays open."""

    reason = "media_gap"


@dataclass(frozen=True, slots=True, repr=False)
class Header:
    stream: int
    seq: int
    sample: int
    final: bool = False

    @classmethod
    def parse(cls, raw: bytes, max_payload: int) -> "Header":
        """Read the fixed fields only. Lookup and order checks follow (MED-2)."""
        if len(raw) > HEADER_BYTES + max_payload:
            raise MediaError("too_large")
        if len(raw) < HEADER_BYTES or raw[0] != 1 or raw[1] > 1 or raw[2] or raw[3]:
            raise MediaError("invalid_media")
        stream, seq, sample = (int.from_bytes(raw[at : at + 4]) for at in (4, 8, 12))
        return cls(stream, seq, sample, raw[1] == 1)

    def encode(self, payload: bytes, fmt: Format) -> bytes:
        """Frame one packet. Refuse what the peer would have to reject."""
        upload = fmt.rate == 16000
        if (
            not 0 < self.stream <= UINT32
            or self.stream % 2 != upload
            or not 0 <= self.seq < UINT32
            or not 0 <= self.sample <= UINT32 - fmt.samples
        ):
            raise ValueError("invalid media header")
        inspect_packet(payload, fmt)
        fields = (self.stream, self.seq, self.sample)
        return bytes((1, self.final, 0, 0)) + b"".join(n.to_bytes(4) for n in fields) + payload
