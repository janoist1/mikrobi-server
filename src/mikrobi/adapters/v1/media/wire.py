"""Binary v1 binding. Parse only the fixed fields until stream lookup succeeds."""

from dataclasses import dataclass

from mikrobi.media.codec.opus import Format, inspect_packet

SCHEMA_DIGEST = "5da8255984d1b8958cba6cad7c2756659f00225efa37668fb795c3a41858f7f0"
HEADER_BYTES = 16
UINT32 = (1 << 32) - 1


class MediaError(ValueError):
    """Fatal protocol error. No wire data in diagnostics."""

    def __init__(self, code: str = "invalid_control") -> None:
        super().__init__(code)
        self.code = code
        self.close = 1009 if code == "too_large" else 1002


class MediaGap(Exception):
    """Cancel the fenced turn, keeping the socket open."""

    reason = "media_gap"


def counter(value: int) -> bool:
    return type(value) is int and 0 <= value <= UINT32


@dataclass(frozen=True, slots=True, repr=False)
class Header:
    stream: int
    seq: int
    sample: int
    final: bool = False

    @classmethod
    def parse(cls, raw: bytes, fmt: Format) -> "Header":
        """MED-1. Even a wrapped sequence must reach the later MED-4 check."""
        if len(raw) > HEADER_BYTES + fmt.max_payload:
            raise MediaError("too_large")
        if (
            type(raw) is not bytes
            or len(raw) < HEADER_BYTES
            or raw[:4] not in (b"\x01\x00\x00\x00", b"\x01\x01\x00\x00")
        ):
            raise MediaError("invalid_media")
        return cls(
            int.from_bytes(raw[4:8]),
            int.from_bytes(raw[8:12]),
            int.from_bytes(raw[12:16]),
            bool(raw[1]),
        )

    def encode(self, payload: bytes, fmt: Format) -> bytes:
        """Prepare bytes without advancing any clock. Caller owns commit order."""
        if not (
            counter(self.stream)
            and self.stream
            and self.stream % 2 == (fmt.rate == 16000)
            and counter(self.seq)
            and self.seq < UINT32
            and counter(self.sample)
            and self.sample + fmt.samples <= UINT32
            and type(self.final) is bool
        ):
            raise ValueError("invalid outbound header")
        inspect_packet(payload, fmt)
        return (
            bytes((1, self.final, 0, 0))
            + self.stream.to_bytes(4)
            + self.seq.to_bytes(4)
            + self.sample.to_bytes(4)
            + payload
        )
