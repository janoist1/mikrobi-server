"""Synchronous, ordered uplink processing. No queue or wall clock."""

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite

from mikrobi.media.codec.opus import Decoder, Format
from mikrobi.media.input.vad import WINDOW, EnergyVad, Vad


@dataclass(frozen=True, slots=True)
class Decision:
    start: int
    end: int
    voiced: bool


@dataclass(frozen=True, slots=True, repr=False)
class Audio:
    start: int
    pcm: bytes
    windows: tuple[Decision, ...]


class Silence(Audio):
    """Negotiated timeline advance with equivalent PCM for recognition."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class Gap:
    sample: int


class InputStream:
    def __init__(
        self,
        frame_ms: int,
        max_payload: int = 512,
        *,
        vad_factory: Callable[[], Vad] = EnergyVad,
        gain: float = 1.0,
    ) -> None:
        if not isfinite(gain) or gain <= 0:
            raise ValueError("invalid VAD gain")
        self._fmt = Format(16000, frame_ms, max_payload)
        self._gain = gain
        self._vad: Vad | None = vad_factory()
        self._decoder = Decoder(self._fmt)
        self._position = 0
        self._tail = b""
        self._trimmed = False

    def __copy__(self) -> None:
        raise TypeError("input state belongs to one stream")

    def packet(self, payload: bytes, *, valid_samples: int | None = None) -> Audio:
        self._require_media()
        try:
            if valid_samples is not None:
                if type(valid_samples) is not int or not 0 < valid_samples < self._fmt.samples:
                    raise ValueError("invalid final sample count")
                self._trimmed = True
            pcm = self._decoder.decode(payload)
            if valid_samples is not None:
                pcm = pcm[: 2 * valid_samples]
            return self._accept(pcm, Audio)
        except BaseException:
            self.close()
            raise

    def silence(self, samples: int) -> Silence:
        self._require_media()
        try:
            if type(samples) is not int or not 0 < samples <= 4800 or samples % self._fmt.samples:
                raise ValueError("invalid silence duration")
            return self._accept(bytes(samples * 2), Silence)
        except BaseException:
            self.close()
            raise

    def _require_media(self) -> None:
        if self._vad is None or self._trimmed:
            self.close()
            raise RuntimeError("media closed")

    def _accept[T: Audio](self, pcm: bytes, result: type[T]) -> T:
        start = self._position
        base = start - len(self._tail) // 2
        data = self._tail + pcm
        width = 2 * WINDOW
        complete = len(data) // width * width
        windows = tuple(
            self._decision(base + i // 2, data[i : i + width]) for i in range(0, complete, width)
        )
        self._tail = data[complete:]
        self._position += len(pcm) // 2
        return result(start, pcm, windows)

    def _decision(self, start: int, pcm: bytes) -> Decision:
        if self._vad is None:
            raise RuntimeError("input closed")
        samples = memoryview(pcm.ljust(2 * WINDOW, b"\0")).cast("h")
        scale = self._gain / 32768
        window = tuple(max(-1.0, min(1.0, s * scale)) for s in samples)
        return Decision(start, start + len(pcm) // 2, self._vad.voiced(window))

    def finish(self) -> tuple[Decision, ...]:
        """End normally. The last decision counts only real timeline samples."""
        if self._vad is None:
            raise RuntimeError("input closed")
        try:
            if not self._tail:
                return ()
            return (self._decision(self._position - len(self._tail) // 2, self._tail),)
        finally:
            self.close()

    def gap(self) -> Gap:
        if self._vad is None:
            raise RuntimeError("input closed")
        self.close()
        return Gap(self._position)

    def close(self) -> None:
        self._tail = b""
        self._vad = None
        self._decoder.close()
