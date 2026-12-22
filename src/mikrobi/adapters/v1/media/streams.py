"""Ordered v1 media for one socket. See package contract for ownership."""

from dataclasses import dataclass

from mikrobi.adapters.v1.media.wire import (
    HEADER_BYTES,
    UINT32,
    Header,
    MediaError,
    MediaGap,
    counter,
)
from mikrobi.media.codec.opus import Format, inspect_packet
from mikrobi.media.input.stream import Audio, Decision, InputStream, Silence


@dataclass(frozen=True, slots=True, repr=False)
class Frame:
    header: Header
    fmt: Format
    audio: Audio | None

    @property
    def end(self) -> int:
        """Full frame end, before any MED-8 trim."""
        return self.header.sample + self.fmt.samples


@dataclass(frozen=True, slots=True, repr=False)
class End:
    packets: int
    samples: int
    trimmed: int = 0
    audio: Audio | None = None
    windows: tuple[Decision, ...] = ()


@dataclass(slots=True, repr=False)
class _Track:
    turn: int = 0
    stream: int = 0
    live: bool = False
    packets: int = 0
    samples: int = 0
    padded: bool = False

    def trim(self, packets: int, samples: int, width: int) -> int:
        if packets != self.packets or not counter(samples) or not counter(packets):
            raise MediaError()
        valid = samples - self.samples
        if self.padded and 0 < valid < width:
            return width - valid
        if not self.padded and valid == 0:
            return 0
        raise MediaError()


@dataclass(slots=True, repr=False)
class _Report:
    accepted: int = 0
    played: int = 0
    underruns: int = 0
    received: bool = False


class Streams:
    def __init__(
        self, up_ms: int, down_ms: int, max_payload: int = 512, *, silence: bool = False
    ) -> None:
        self.up = Format(16000, up_ms, max_payload)
        self.down = Format(24000, down_ms, max_payload)
        self._suppression = silence
        self._up = _Track()
        self._down = _Track()
        self._turn = self._fenced = 0
        self._closed = self._draining = False
        self._last = b""
        self._input: InputStream | None = None
        self._pre = 0
        self._manual = False
        self._device_close: tuple[str, int, int] | None = None
        self._server_close: str | None = None
        self._report = _Report()
        self._previous = _Track()
        self.discarded = 0

    def __copy__(self) -> None:
        raise TypeError("stream state belongs to one socket")

    @property
    def busy(self) -> bool:
        return self._up.live or self._down.live or self._draining

    def _active(self) -> None:
        if self._closed:
            raise RuntimeError("media session closed")

    def _require(self, condition: bool) -> None:
        self._active()
        if not condition:
            self.close()
            raise MediaError()

    def _discard(self) -> None:
        self.discarded += 1

    def _purge(self) -> None:
        self._last = b""
        self._up.live = self._down.live = self._draining = False
        if self._input is not None:
            self._input.close()
            self._input = None

    def close(self) -> None:
        self._closed = True
        self._purge()

    def fence(self, turn: int) -> None:
        """Retire the current turn once, retaining marks and playout bounds."""
        self._active()
        if turn < self._turn:
            return
        self._require(counter(turn) and turn > 0 and (turn == self._turn or not self.busy))
        self._turn = self._fenced = turn
        self._purge()

    def _gap(self) -> MediaGap:
        self.fence(self._turn)
        return MediaGap()

    def _open(self, turn: int, stream: int, *, upload: bool, crossed: bool = False) -> _Track:
        track = self._up if upload else self._down
        first = 1 if upload else 2
        expected = track.stream + 2 if track.stream else first
        self._require(
            not self.busy
            and counter(turn)
            and turn > 0
            and turn >= self._turn
            and counter(stream)
            and stream == expected
            and (turn == self._fenced if crossed else turn > self._fenced)
            and (not upload or turn > max(self._up.turn, self._down.turn))
        )
        self._turn = turn
        return _Track(turn, stream, not crossed)

    def retire_crossed_upload(self, turn: int, stream: int) -> None:
        """FEN-5 only. Owner verified reserved phase and unanswered local cancel."""
        self._up = self._open(turn, stream, upload=True, crossed=True)
        self._discard()

    def open_upload(
        self, turn: int, stream: int, pre_samples: int = 0, *, manual: bool = False
    ) -> None:
        self._require(counter(pre_samples) and pre_samples <= 8000)
        self._up = self._open(turn, stream, upload=True)
        self._pre, self._manual = pre_samples, manual
        self._device_close = self._server_close = None
        try:
            self._input = InputStream(self.up.frame_ms, self.up.max_payload)
        except BaseException:
            self.close()
            raise

    def open_playback(self, turn: int, stream: int) -> None:
        track = self._open(turn, stream, upload=False)
        self._previous, self._down = self._down, track
        self._report = _Report()

    def prepare(
        self, turn: int, stream: int, payload: bytes, *, final: bool = False
    ) -> bytes | None:
        """Preview the next write. Commit or abandon it before preparing another."""
        self._active()
        d = self._down
        if not d.live or turn != d.turn or stream != d.stream:
            self._discard()
            return None
        if d.padded:
            raise ValueError("playback awaiting end")
        return Header(stream, d.packets, d.samples, final).encode(payload, self.down)

    def receive(self, raw: bytes) -> Frame | None:
        """D to S. Inspect before invoking the stream decoder."""
        return self._packet(raw, self._up, self.up)

    def commit(self, raw: bytes) -> Frame | None:
        """S to D. Only committed frames may contribute to playback reports."""
        return self._packet(raw, self._down, self.down)

    def _packet(self, raw: bytes, track: _Track, fmt: Format) -> Frame | None:
        self._active()
        try:
            h = Header.parse(raw, fmt)
            if not h.stream or h.stream > track.stream or h.stream % 2 != (track is self._up):
                raise MediaError("invalid_media")
            if not track.live or h.stream != track.stream:
                self._discard()
                return None
            inspect_packet(raw[HEADER_BYTES:], fmt)
            if raw == self._last:
                self._discard()
                return None
            if track.padded:
                raise MediaError("invalid_media")
            if (
                h.seq != track.packets
                or h.sample != track.samples
                or h.seq == UINT32
                or h.sample + fmt.samples > UINT32
            ):
                raise self._gap()
            audio = None
            if self._input is not None and not h.final:
                audio = self._input.packet(raw[HEADER_BYTES:])
            self._last = raw
            track.packets += 1
            track.padded = h.final
            if not h.final:
                track.samples += fmt.samples
            return Frame(h, fmt, audio)
        except MediaGap:
            raise
        except MediaError:
            self.close()
            raise
        except ValueError:
            self.close()
            raise MediaError("invalid_media") from None
        except BaseException:
            self.close()
            raise

    def _lookup(self, track: _Track, turn: int, stream: int, *, draining: bool = False) -> bool:
        self._require(
            counter(stream) and 0 < stream <= track.stream and stream % 2 == (track is self._up)
        )
        if stream != track.stream or not (track.live or draining):
            self._discard()
            return False
        self._require(turn == track.turn)
        return True

    def silence(self, turn: int, stream: int, sample: int, samples: int) -> Silence | None:
        self._require(self._suppression)
        u = self._up
        if not self._lookup(u, turn, stream):
            return None
        self._require(
            not u.padded
            and u.samples >= self._pre
            and counter(samples)
            and 0 < samples <= 4800
            and samples % self.up.samples == 0
        )
        if not counter(sample) or sample != u.samples or sample + samples > UINT32:
            raise self._gap()
        assert self._input is not None
        try:
            span = self._input.silence(samples)
        except BaseException:
            self.close()
            raise
        u.samples += samples
        return span

    def _trim(self, track: _Track, packets: int, samples: int, width: int) -> int:
        try:
            return track.trim(packets, samples, width)
        except MediaError:
            self.close()
            raise

    def _finish(self, packets: int, samples: int, trimmed: int = 0) -> End:
        """Decode a held packet only once the sender supplied a valid boundary."""
        assert self._input is not None
        try:
            tail = None
            if trimmed:
                tail = self._input.packet(
                    self._last[HEADER_BYTES:], valid_samples=self.up.samples - trimmed
                )
            windows = self._input.finish()
        except ValueError:
            self.close()
            raise MediaError("invalid_media") from None
        except BaseException:
            self.close()
            raise
        self._input = None
        self._up.live = False
        self._last = b""
        return End(packets, samples, trimmed, tail, windows)

    def _extends(self, packets: int, samples: int) -> bool:
        """CLO-3. Could the ignored suffix extend our accepted prefix?"""
        u, width = self._up, self.up.samples
        count, extra = packets - u.packets, samples - u.samples
        if u.padded:
            return count == 0 and 0 < extra < width
        frames, remainder = divmod(extra, width)
        whole = count - int(remainder != 0)
        if whole < 0 or frames < whole:
            return False
        # Silence may occur only after whole packets cover pre-roll, before a tail.
        return frames == whole or (self._suppression and u.samples + whole * width >= self._pre)

    def _upload_id(self, turn: int, stream: int) -> bool:
        self._require(counter(turn) and turn > 0 and counter(stream) and stream > 0)
        if turn <= self._fenced or turn < self._turn:
            self._discard()
            return False
        self._require(turn == self._up.turn and stream == self._up.stream)
        return True

    def listen_close(
        self, turn: int, stream: int, reason: str, packets: int, samples: int
    ) -> End | None:
        """Accept D's end, or check a crossed close without releasing more PCM."""
        if not self._upload_id(turn, stream):
            return None
        self._require(
            reason in ("stop", "limit")
            and counter(samples)
            and samples >= self._pre
            and counter(packets)
        )
        close = (reason, packets, samples)
        if self._device_close is not None:
            self._require(close == self._device_close)
            self._discard()
            return None
        self._device_close = close
        if self._server_close is not None:
            self._require(self._extends(packets, samples))
            self._discard()
            return None
        trimmed = self._trim(self._up, packets, samples, self.up.samples)
        return self._finish(packets, samples, trimmed)

    def stop_upload(self, turn: int, stream: int, reason: str) -> End | None:
        """Decide S's authoritative counts, excluding any held packet."""
        if not self._upload_id(turn, stream):
            return None
        self._require(reason == "timeout" or (reason == "endpoint" and not self._manual))
        if self._server_close is not None:
            self._require(reason == self._server_close)
            self._discard()
            return None
        self._require(self._up.live)
        self._server_close = reason
        return self._finish(self._up.packets - int(self._up.padded), self._up.samples)

    def media_end(self, turn: int, stream: int, packets: int, samples: int) -> End | None:
        d = self._down
        if not self._lookup(d, turn, stream):
            return None
        trimmed = self._trim(d, packets, samples, self.down.samples)
        d.samples = samples
        d.live = False
        self._draining = True
        self._last = b""
        return End(packets, samples, trimmed)

    def playout(
        self,
        turn: int,
        stream: int,
        accepted: int,
        played: int,
        queued_ms: int,
        underruns: int,
        drained: bool,
    ) -> bool:
        d, last = self._down, self._report
        if not self._lookup(d, turn, stream, draining=self._draining):
            return False
        whole = accepted * self.down.samples
        self._require(
            all(counter(value) for value in (accepted, played, queued_ms, underruns))
            and last.accepted <= accepted <= d.packets
            and last.played <= played <= min(whole, d.samples)
            and last.underruns <= underruns
            and queued_ms <= (whole - played) // 24
            and type(drained) is bool
            and (
                not drained
                or (
                    self._draining
                    and accepted == d.packets
                    and played == d.samples
                    and queued_ms == 0
                )
            )
        )
        self._report = _Report(accepted, played, underruns, True)
        if drained:
            self._draining = False
        return True

    def valid_report(
        self, turn: int, stream: int | None, played: int | None, *, crossed: bool
    ) -> bool:
        """FEN-3. Previous playback was necessarily drained before this open."""
        d = self._down
        if turn != d.turn:
            return stream is None and played is None
        if stream == d.stream:
            return (
                played is not None
                and counter(played)
                and self._report.played <= played <= d.samples
            )
        if not crossed or self._report.received:
            return False
        if self._previous.turn != turn:
            return stream is None and played is None
        return stream == self._previous.stream and played == self._previous.samples
