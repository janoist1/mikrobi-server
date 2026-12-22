"""Both directions of one socket. See the package contract for ownership."""

from collections.abc import Callable

from mikrobi.adapters.v1.media.tracks import End, Frame, Playback, Upload
from mikrobi.adapters.v1.media.wire import UINT32, Header, MediaError, MediaGap
from mikrobi.media.codec.opus import Format
from mikrobi.media.input.stream import InputStream, Silence


class Streams:
    def __init__(
        self,
        up_ms: int,
        down_ms: int,
        max_payload: int = 512,
        *,
        silence: bool = False,
        new_input: Callable[[int, int], InputStream] = InputStream,
    ) -> None:
        """Take the confirmed profile. new_input(frame_ms, max_payload) runs per upload."""
        self.up = Format(16000, up_ms, max_payload)
        self.down = Format(24000, down_ms, max_payload)
        self.discarded = 0
        self._suppression = silence
        self._new_input = new_input
        self._closed = False
        # The newest opened ID per direction, minus one step before the first (IDS-2).
        self._up_id = -1
        self._down_id = 0
        # The active turn's streams. They stay after their end until the fence.
        self._upload: Upload | None = None
        self._playback: Playback | None = None

    @property
    def busy(self) -> bool:
        """HDX-1. A playback stream occupies the socket until it has drained."""
        up, down = self._upload, self._playback
        return bool((up and not up.ended) or (down and not down.drained))

    @property
    def next_playback(self) -> int:
        """The ID for the next media_begin. A withdrawn one is used again."""
        return self._down_id + 2

    def fence(self) -> None:
        """Retire both streams at once. Their IDs stay retired."""
        if self._upload is not None:
            self._upload.release()
        self._upload = self._playback = None

    def close(self) -> None:
        self._closed = True
        self.fence()

    def _apply[T](self, step: Callable[[], T | None]) -> T | None:
        """Run one step. A gap retires the turn, any other failure the session."""
        result = None
        if not self._closed:
            try:
                result = step()
            except MediaGap:
                self.fence()
                raise
            except BaseException:
                self.close()
                raise
        self.discarded += result is None
        return result

    def _claim(self, stream: int, expected: int) -> int:
        if self.busy or stream != expected or stream > UINT32:
            raise MediaError
        return stream

    def _known(self, stream: int, *, up: bool, code: str = "invalid_control") -> None:
        """IDS-3. Only an ID that was opened in this direction can be late."""
        if not 0 < stream <= (self._up_id if up else self._down_id) or stream % 2 != up:
            raise MediaError(code)

    # Upload, D to S

    def open_upload(
        self, stream: int, pre_samples: int = 0, *, manual: bool = False
    ) -> Upload | None:
        def step() -> Upload:
            self._up_id = self._claim(stream, self._up_id + 2)
            source = self._new_input(self.up.frame_ms, self.up.max_payload)
            self._upload = Upload(stream, self.up, source, pre_samples, manual, self._suppression)
            return self._upload

        return self._apply(step)

    def skip_upload(self, stream: int) -> None:
        """FEN-5. Retire the ID of an open that crossed S's cancel, as the turn decided."""

        def step() -> None:
            self._up_id = self._claim(stream, self._up_id + 2)

        self._apply(step)

    def receive(self, raw: bytes) -> Frame | None:
        def step() -> Frame | None:
            header = Header.parse(raw, self.up.max_payload)
            self._known(header.stream, up=True, code="invalid_media")
            upload = self._live_upload(header.stream)
            return upload.take(header, raw) if upload else None

        return self._apply(step)

    def silence(self, stream: int, sample: int, samples: int) -> Silence | None:
        def step() -> Silence | None:
            if not self._suppression:
                raise MediaError
            self._known(stream, up=True)
            upload = self._live_upload(stream)
            return upload.skip(sample, samples) if upload else None

        return self._apply(step)

    def listen_close(self, stream: int, reason: str, packets: int, samples: int) -> End | None:
        """D's close. A crossed one is checked against S's counts, which stand."""

        def step() -> End | None:
            self._known(stream, up=True)
            if self._upload is None and self._playback is None:
                return None  # Fenced since D sent it.
            if self._upload is None or self._upload.stream != stream:
                raise MediaError
            return self._upload.close(reason, packets, samples)

        return self._apply(step)

    def stop_upload(self, stream: int, reason: str) -> End | None:
        """S's `endpoint` or `timeout`. None means do not send a listen_close."""

        def step() -> End | None:
            upload = self._live_upload(stream)
            if upload is None or (upload.manual and reason == "endpoint"):
                return None
            return upload.stop()

        return self._apply(step)

    def _live_upload(self, stream: int) -> Upload | None:
        upload = self._upload
        return upload if upload and upload.stream == stream and not upload.ended else None

    # Playback, S to D

    def open_playback(self, stream: int) -> Playback | None:
        def step() -> Playback:
            self._down_id = self._claim(stream, self.next_playback)
            self._playback = Playback(stream, self.down)
            return self._playback

        return self._apply(step)

    def commit(self, raw: bytes) -> Frame | None:
        def step() -> Frame | None:
            header = Header.parse(raw, self.down.max_payload)
            self._known(header.stream, up=False, code="invalid_media")
            playback = self._live_playback(header.stream)
            return playback.take(header, raw) if playback and not playback.ended else None

        return self._apply(step)

    def end_playback(self, stream: int, packets: int, samples: int) -> End | None:
        def step() -> End | None:
            self._known(stream, up=False)
            playback = self._live_playback(stream)
            return playback.finish(packets, samples) if playback and not playback.ended else None

        return self._apply(step)

    def playout(
        self,
        stream: int,
        accepted: int,
        played: int,
        queued_ms: int,
        underruns: int,
        drained: bool,
    ) -> Playback | None:
        """Check D's report against what was committed. Return the updated stream."""

        def step() -> Playback | None:
            self._known(stream, up=False)
            playback = self._live_playback(stream)
            if playback:
                playback.report(accepted, played, queued_ms, underruns, drained)
            return playback

        return self._apply(step)

    def _live_playback(self, stream: int) -> Playback | None:
        playback = self._playback
        return playback if playback and playback.stream == stream and not playback.drained else None
