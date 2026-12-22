"""Single-owner pull path from provider bytes to the session FIFO."""

from asyncio import Event, sleep
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from mikrobi.media.codec.opus import Encoder, Format
from mikrobi.sessions.core.ports import Clock, Fence, Outbound, Priority
from mikrobi.sessions.core.session import Session

STALL_US = 1_000_000
# Neither the outbound port nor the injected clock has a writable notification.
RECHECK_US = 5_000
CHUNKS_PER_PASS = 64


@dataclass(frozen=True, slots=True, repr=False)
class Packet:
    seq: int
    sample: int
    valid_samples: int
    padded: bool
    payload: bytes


class OutputStream:
    """One live playback token, one producer. See package contract."""

    def __init__(
        self,
        session: Session,
        fence: Fence,
        clock: Clock,
        fmt: Format,
        packet: Callable[[Packet], bytes],
        media_end: Callable[[int, int], str],
        timeout_cancel: str,
        *,
        filler: bool = False,
    ) -> None:
        if fmt.rate != 24000 or not fence.stream or fence.stream % 2:
            raise ValueError("invalid playback profile")
        self._session = session
        self._out: Outbound = session
        self._token = fence
        self._clock = clock
        self._fmt = fmt
        self._packet = packet
        self._end = media_end
        self._cancel = timeout_cancel
        self._priority = Priority.FILLER if filler else Priority.NORMAL
        self._step = fmt.frame_ms * 1000
        self._credit = min(12, 240 // fmt.frame_ms)
        self._packets = self._samples = 0
        self._accepted = self._played = 0
        self._next = self._report_due = 0
        self._deadline: int | None = None
        self._unsent = self._ended = self._started = self._closed = False
        self._pending = Event()
        self._drained = Event()

    async def play(self, chunks: AsyncIterator[bytes]) -> int:
        if self._started or not self._session.live(self._token):
            raise RuntimeError("playback unavailable")
        self._started = True
        if not self._session.spawn(self._token, self._watch):
            raise RuntimeError("playback unavailable")
        try:
            await self._encode(chunks)
            self._require_live()
            self._arm()
            await self._send(self._end(self._packets, self._samples))
            self._ended = True
            await self._drained.wait()
            self._require_live()
            return self._samples
        finally:
            self._closed = True
            self._pending.set()

    async def _encode(self, chunks: AsyncIterator[bytes]) -> None:
        encoder = Encoder(self._fmt)
        size = 2 * self._fmt.samples
        tail = bytearray()
        pulls = 0
        try:
            async for chunk in chunks:
                self._require_live()
                if type(chunk) is not bytes:
                    raise ValueError("expected PCM bytes")
                offset = 0
                while offset < len(chunk):
                    self._arm()
                    count = min(size - len(tail), len(chunk) - offset)
                    tail.extend(chunk[offset : offset + count])
                    offset += count
                    if len(tail) == size:
                        await self._emit(encoder, bytes(tail))
                        tail.clear()
                # Even an immediately ready source of tiny chunks must yield to abort.
                pulls += 1
                if pulls % CHUNKS_PER_PASS == 0:
                    await sleep(0)
                    self._require_live()
            if len(tail) % 2:
                raise ValueError("incomplete PCM sample")
            if tail:
                await self._emit(encoder, bytes(tail))
        finally:
            tail.clear()
            encoder.close()

    async def _emit(self, encoder: Encoder, pcm: bytes) -> None:
        await self._pace()
        valid = len(pcm) // 2
        if self._samples + valid >= 2**32:
            raise ValueError("playback clock exhausted")
        payload = encoder.encode(pcm.ljust(self._fmt.samples * 2, b"\0"))
        if self._priority == Priority.NORMAL and not self._packets:
            self._session.mark(self._token, "server_first_opus")
        packet = Packet(self._packets, self._samples, valid, valid < self._fmt.samples, payload)
        await self._send(self._packet(packet))
        self._samples += valid
        self._packets += 1
        self._unsent = False
        if self._packets >= 2:
            now = self._clock.now
            due = max(self._next, self._report_due)
            # Keep the media clock through small wake errors. Rebase after
            # starvation instead of spending missed ticks on a catch-up burst.
            if self._packets == 2 or now - due > self._step // 2:
                due = now
            self._next = due + self._step
            self._report_due = 0

    async def _send(self, frame: bytes | str) -> None:
        while True:
            self._require_live()
            if self._out.send(self._token, frame, self._priority):
                return
            await self._wait(RECHECK_US)

    async def _pace(self) -> None:
        while True:
            self._require_live()
            now = self._clock.now
            if self._next > now:
                await self._wait(self._next - now)
                continue
            # Only the second startup frame may queue behind another write.
            if self._session.output_depth > int(self._packets == 1):
                await self._wait(RECHECK_US)
                if self._packets >= 2 and not self._session.output_depth:
                    self._next = self._clock.now + self._step
                continue
            # Charge partially played packets in full until the next boundary.
            outstanding = self._packets - self._played // self._fmt.samples
            if outstanding >= self._credit:
                await self._wait(RECHECK_US)
                continue
            delay = self._report_due - now
            if delay <= 0:
                return
            await self._wait(min(delay, RECHECK_US))

    async def _wait(self, us: int) -> None:
        assert self._deadline is not None
        await self._clock.delay(min(us, max(0, self._deadline - self._clock.now)))

    def _arm(self) -> None:
        self._unsent = True
        if self._deadline is None:
            self._deadline = self._clock.now + STALL_US
            self._pending.set()

    def _live(self) -> bool:
        if self._closed or not self._session.live(self._token):
            return False
        if self._deadline is not None and self._clock.now >= self._deadline:
            self._session.trace.increment("timeouts")
            self._session.cancel(self._token, self._cancel)
            return False
        return True

    def _require_live(self) -> None:
        if not self._live():
            raise RuntimeError("playback stopped")

    async def _watch(self, token: Fence) -> None:
        """The producer may be suspended in its next read, even with a partial frame."""
        while self._live() and not self._drained.is_set():
            if self._deadline is None:
                self._pending.clear()
                await self._pending.wait()
            else:
                await self._wait(RECHECK_US)

    def playout(
        self, fence: Fence, accepted: int, played: int, queued_ms: int, drained: bool
    ) -> bool:
        """Apply one owner-validated MED-9 report, ignoring retired or foreign callbacks."""
        if (
            fence is not self._token
            or not self._started
            or self._drained.is_set()
            or not self._live()
        ):
            return False
        if (
            not self._accepted <= accepted <= self._packets
            or not self._played <= played <= min(self._samples, accepted * self._fmt.samples)
            or not 0 <= queued_ms <= (accepted * self._fmt.samples - played) // 24
            or (drained and (not self._ended or played != self._samples or queued_ms))
        ):
            raise ValueError("invalid playback progress")
        if drained:
            self._deadline = None
            self._drained.set()
            return True

        # A new report replaces the estimate. Include the unacknowledged suffix
        # and wait until at most one frame remains before adding the next.
        now = self._clock.now
        self._report_due = now + queued_ms * 1000 + (self._packets - accepted - 1) * self._step
        if not self._unsent and played == self._samples:
            self._deadline = None
        elif accepted > self._accepted or played > self._played:
            self._deadline = now + STALL_US
        self._accepted, self._played = accepted, played
        return True
