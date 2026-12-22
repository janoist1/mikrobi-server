"""One negotiated direction and one native handle per ordered stream."""

from collections.abc import Callable
from ctypes import c_int16
from dataclasses import dataclass

from opuslib_next import APPLICATION_AUDIO, OpusError  # type: ignore[import-untyped]
from opuslib_next.api import decoder, encoder, libopus  # type: ignore[import-untyped]
from opuslib_next.api.ctl import set_bitrate  # type: ignore[import-untyped]


@dataclass(frozen=True, slots=True)
class Format:
    rate: int
    frame_ms: int
    max_payload: int = 512

    def __post_init__(self) -> None:
        if type(self.rate) is not int or self.rate not in (16000, 24000):
            raise ValueError("invalid sample rate")
        if type(self.frame_ms) is not int or self.frame_ms not in (20, 40, 60):
            raise ValueError("invalid duration")
        if type(self.max_payload) is not int or not 512 <= self.max_payload <= 1275:
            raise ValueError("invalid payload cap")

    @property
    def samples(self) -> int:
        return self.rate * self.frame_ms // 1000


def inspect_packet(payload: bytes, fmt: Format) -> None:
    if type(payload) is not bytes or not 1 <= len(payload) <= fmt.max_payload:
        raise ValueError("invalid Opus payload length")
    if decoder.packet_get_nb_channels(payload) != 1:
        raise ValueError("expected mono Opus")
    # TOC queries alone miss truncated lengths, uneven CBR and invalid padding.
    # opus_packet_parse requires space for up to 48 signed 16-bit frame sizes.
    sizes = (c_int16 * 48)()
    frames = libopus.opus_packet_parse(payload, len(payload), None, None, sizes, None)
    if (
        frames <= 0
        or frames * decoder.packet_get_samples_per_frame(payload, fmt.rate) != fmt.samples
    ):
        raise ValueError("invalid Opus layout or duration")


def _check_pcm(pcm: bytes, fmt: Format) -> None:
    # The binding casts the input to a pointer and trusts the supplied sample count.
    if type(pcm) is not bytes or len(pcm) != fmt.samples * 2:
        raise ValueError("invalid PCM length")


class _Codec:
    _state: object | None = None

    def __init__(self, fmt: Format, destroy: Callable[[object], None], state: object) -> None:
        self._fmt = fmt
        self._destroy = destroy
        self._state = state

    def __copy__(self) -> None:
        raise TypeError("codec state belongs to one stream")

    def close(self) -> None:
        if self._state is not None:
            state, self._state = self._state, None
            self._destroy(state)

    def __del__(self) -> None:
        self.close()


class Encoder(_Codec):
    def __init__(self, fmt: Format) -> None:
        super().__init__(fmt, encoder.destroy, encoder.create_state(fmt.rate, 1, APPLICATION_AUDIO))
        try:
            encoder.encoder_ctl(self._state, set_bitrate, 28000)
        except BaseException:
            self.close()
            raise

    def encode(self, pcm: bytes) -> bytes:
        if self._state is None:
            raise RuntimeError("encoder closed")
        try:
            _check_pcm(pcm, self._fmt)
            packet: bytes = encoder.encode(
                self._state, pcm, self._fmt.samples, self._fmt.max_payload
            )
            inspect_packet(packet, self._fmt)
            return packet
        except BaseException:
            self.close()
            raise


class Decoder(_Codec):
    def __init__(self, fmt: Format) -> None:
        super().__init__(fmt, decoder.destroy, decoder.create_state(fmt.rate, 1))

    def decode(self, payload: bytes) -> bytes:
        if self._state is None:
            raise RuntimeError("decoder closed")
        try:
            inspect_packet(payload, self._fmt)
            pcm: bytes = decoder.decode(
                self._state, payload, len(payload), self._fmt.samples, False, 1
            )
            _check_pcm(pcm, self._fmt)
            return pcm
        except OpusError:
            self.close()
            raise ValueError("invalid Opus data") from None
        except BaseException:
            self.close()
            raise
