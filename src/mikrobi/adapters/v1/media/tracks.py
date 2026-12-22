"""One stream in one direction: its clock, its held frame and its end."""

from dataclasses import dataclass

from mikrobi.adapters.v1.media.wire import HEADER_BYTES, UINT32, Header, MediaError, MediaGap
from mikrobi.media.codec.opus import Format, inspect_packet
from mikrobi.media.input.stream import Audio, Decision, InputStream, Silence

MAX_SILENCE_MS = 300


@dataclass(frozen=True, slots=True, repr=False)
class Frame:
    """One accepted packet. `end` is exclusive and ignores padding.

    An upload packet has audio unless it is padded: that waits for its end control.
    """

    header: Header
    end: int
    audio: Audio | None = None


@dataclass(frozen=True, slots=True, repr=False)
class End:
    """The final counts. An upload adds its released tail and the last VAD windows."""

    packets: int
    samples: int
    trimmed: int = 0
    audio: Audio | None = None
    windows: tuple[Decision, ...] = ()


class Track:
    """Inv: packets counts a held padded frame, samples does not (MED-6)."""

    def __init__(self, stream: int, fmt: Format) -> None:
        self.stream = stream
        self.fmt = fmt
        self.packets = 0
        self.samples = 0
        self.ended = False
        self._held = False
        self._last = b""

    def take(self, header: Header, raw: bytes) -> Frame | None:
        """MED-2 from the payload check on. None is an identical repeat (MED-5)."""
        try:
            inspect_packet(raw[HEADER_BYTES:], self.fmt)
        except ValueError:
            raise MediaError("invalid_media") from None
        if raw == self._last:
            return None
        if self._held:
            raise MediaError("invalid_media")
        end = header.sample + self.fmt.samples
        if (header.seq, header.sample) != (self.packets, self.samples):
            raise MediaGap
        if header.seq == UINT32 or end > UINT32:
            raise MediaGap
        self._last = raw
        self.packets += 1
        self._held = header.final
        if not header.final:
            self.samples = end
        return Frame(header, end)

    def finish(self, packets: int, samples: int) -> End:
        """MED-8. The sender's counts release the valid part of a held frame."""
        extra = samples - self.samples
        exact = 0 < extra < self.fmt.samples if self._held else extra == 0
        if packets != self.packets or not exact:
            raise MediaError
        trimmed = self.fmt.samples - extra if self._held else 0
        self.samples = samples
        self.ended = True
        self._last = b""
        return End(packets, samples, trimmed)

    def release(self) -> None:
        """Drop audio. The counts stay readable for D's reports."""
        self._last = b""


class Upload(Track):
    """Capture from D. Exactly one side's counts end it (CLO-1 to CLO-4)."""

    def __init__(
        self, stream: int, fmt: Format, source: InputStream, pre: int, manual: bool, silence: bool
    ) -> None:
        super().__init__(stream, fmt)
        self._input = source
        self._pre = pre
        self.manual = manual
        self._suppression = silence
        self._device_close: tuple[str, int, int] | None = None

    def take(self, header: Header, raw: bytes) -> Frame | None:
        frame = super().take(header, raw)
        if frame is None or header.final:
            return frame
        # MED-3 has passed, so a failure from here on is a local fault and no MediaError.
        return Frame(header, frame.end, self._input.packet(raw[HEADER_BYTES:]))

    def skip(self, sample: int, samples: int) -> Silence:
        """MED-7. Declared silence moves the position and no sequence number."""
        frame, limit = self.fmt.samples, MAX_SILENCE_MS * self.fmt.rate // 1000
        whole = samples in range(frame, limit + 1, frame)
        if not whole or sample < self._pre or self._held:
            raise MediaError
        if sample != self.samples or sample + samples > UINT32:
            raise MediaGap
        self.samples += samples
        return self._input.silence(samples)

    def close(self, reason: str, packets: int, samples: int) -> End | None:
        """D's close. None if it repeats itself or S had already closed."""
        close = (reason, packets, samples)
        if self._device_close is not None:
            if close != self._device_close:
                raise MediaError
            return None
        if samples < self._pre:
            raise MediaError
        if self.ended:
            if not self._extends(packets, samples):
                raise MediaError
            self._device_close = close
            return None
        payload = self._last[HEADER_BYTES:]
        end = self.finish(packets, samples)
        self._device_close = close
        valid = self.fmt.samples - end.trimmed
        tail = self._input.packet(payload, valid_samples=valid) if end.trimmed else None
        return End(packets, samples, end.trimmed, tail, self._input.finish())

    def _extends(self, packets: int, samples: int) -> bool:
        """CLO-3. Whether D can have reached these counts from what S accepted.

        Each further packet is a whole frame, except one short last frame.
        Only silence adds frames without packets, and only after the pre-roll.
        """
        more, extra = packets - self.packets, samples - self.samples
        if self._held:
            return more == 0 and 0 < extra < self.fmt.samples
        frames, rest = divmod(extra, self.fmt.samples)
        whole = more - (rest > 0)
        if not 0 <= whole <= frames:
            return False
        covered = self.samples + whole * self.fmt.samples >= self._pre
        return whole == frames or (self._suppression and covered)

    def stop(self) -> End:
        """S's close (CLO-2). A held frame counts in neither number."""
        self.ended = True
        self._last = b""
        return End(self.packets - self._held, self.samples, windows=self._input.finish())

    def release(self) -> None:
        super().release()
        self._input.close()


class Playback(Track):
    """Audio that the socket took, and what D last reported about it (MED-9)."""

    def __init__(self, stream: int, fmt: Format) -> None:
        super().__init__(stream, fmt)
        self.accepted = 0
        self.played = 0
        self.underruns = 0
        self.reported = False
        self.drained = False

    def report(
        self, accepted: int, played: int, queued_ms: int, underruns: int, drained: bool
    ) -> None:
        # `queued_ms` is unsigned, so its bound also keeps `played` inside accepted frames.
        waiting = accepted * self.fmt.samples - played
        possible = (
            self.accepted <= accepted <= self.packets
            and self.played <= played <= self.samples
            and self.underruns <= underruns
            and queued_ms <= waiting * 1000 // self.fmt.rate
        )
        complete = (accepted, played, queued_ms) == (self.packets, self.samples, 0)
        if not possible or (drained and not (self.ended and complete)):
            raise MediaError
        self.accepted, self.played, self.underruns = accepted, played, underruns
        self.reported, self.drained = True, drained

    def may_stop_at(self, played: int) -> bool:
        """The count bounds of FEN-3 for `cancelled`. The turn picks the stream."""
        return self.played <= played <= self.samples
