"""Single-owner pull path from provider bytes to the session FIFO."""

from asyncio import Event, sleep
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from mikrobi.media.codec.opus import Encoder, Format
from mikrobi.media.output.pace import CREDIT_US, Pace
from mikrobi.sessions.core.ports import Clock, Fence, Outbound, Priority
from mikrobi.sessions.core.session import Session

# A device that reports the same position for this long, with media to play, is dead.
STALL_US = 1_000_000
# Without any progress. The robot waits as long for its next packet, and a pong may take as
# long, so a longer pause has no listener behind it. A reconnect ends the session at once.
QUIET_US = 10_000_000
# Neither the outbound port nor the injected clock has a writable notification.
RECHECK_US = 5_000
CHUNKS_PER_PASS = 64
# Ready passes in which an unblocked transport commits what we queued.
COMMIT_PASSES = 4
# Half of the 1 s PCM budget. The rest is for our partial frame and the producer.
MAX_CHUNK = 24_000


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
        self._device = Pace(fmt.frame_ms * 1000)
        self._packets = self._samples = 0
        self._accepted = self._played = 0
        self._deadline: int | None = None
        self._heard = 0
        self._stuck: int | None = None  # Reported time without a sound, while it has media.
        self._unsent = self._ended = self._started = self._closed = False
        self._pending = Event()
        self._reported = Event()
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
                if type(chunk) is not bytes or len(chunk) > MAX_CHUNK:
                    raise ValueError("expected bounded PCM bytes")
                offset = 0
                while offset < len(chunk):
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
        self._arm()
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
        await self._settle()

    def _observe(self) -> None:
        """Queued controls may delay the count of our commits, never advance it."""
        committed = max(self._accepted, self._packets - self._session.output_depth)
        self._device.commit(committed, self._clock.now)

    async def _settle(self) -> None:
        """Date a prompt commit now. The next chunk or timer may be far away."""
        for _ in range(COMMIT_PASSES):
            if not self._session.output_depth:
                break
            await sleep(0)
        self._observe()

    async def _send(self, frame: bytes | str) -> None:
        while True:
            self._require_live()
            if self._out.send(self._token, frame, self._priority):
                return
            await self._wait(RECHECK_US)

    async def _pace(self) -> None:
        while True:
            await self._settle()
            self._require_live()
            # Charge every queued frame, so that a full FIFO stops us before encode.
            queued = self._session.output_depth
            delay = self._device.wait(queued, self._clock.now)
            if delay == 0:
                return
            if queued:
                await self._wait(RECHECK_US)
            elif delay is not None:
                await self._wait(delay)
            else:
                # No timer, so that its lag cannot starve the device. _watch owns the deadline.
                self._reported.clear()
                await self._reported.wait()

    async def _wait(self, us: int) -> None:
        assert self._deadline is not None
        await self._clock.delay(min(us, max(0, self._deadline - self._clock.now)))

    def _arm(self) -> None:
        """Only for what we can send. A partial frame waits for the provider, not the device."""
        self._unsent = True
        if self._deadline is None:
            self._deadline = self._clock.now + QUIET_US
            self._pending.set()

    def _live(self) -> bool:
        if self._closed or not self._session.live(self._token):
            return False
        if self._deadline is not None and self._clock.now >= self._deadline:
            self._expire()
            return False
        return True

    def _expire(self) -> None:
        self._session.trace.increment("timeouts")
        self._session.cancel(self._token, self._cancel)

    def _require_live(self) -> None:
        if not self._live():
            raise RuntimeError("playback stopped")

    async def _watch(self, token: Fence) -> None:
        """The producer may be suspended in its next read while the network is quiet."""
        while self._live() and not self._drained.is_set():
            self._observe()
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

        now = self._clock.now
        if self._stalled(accepted, played, now):
            self._expire()
            return False
        if not self._unsent and played == self._samples:
            self._deadline = None
        elif played > self._played or accepted > self._accepted:
            self._deadline = now + QUIET_US
        self._accepted, self._played = accepted, played
        self._observe()
        self._device.report(accepted, played * 1000 // 24, now)
        self._reported.set()
        return True

    def _stalled(self, accepted: int, played: int, now: int) -> bool:
        """Only reports prove a dead device, and never the silence between two of them.

        After a pause the late ones come at once, and the first may repeat an old position. So
        no gap counts for more than one report period.
        """
        # The device holds a padded frame until media_end, which may still be under way.
        whole = min(accepted, self._samples // self._fmt.samples) * self._fmt.samples
        if played >= whole:
            self._stuck = None
        elif self._stuck is None or played > self._played:
            self._stuck = 0
        else:
            self._stuck += min(now - self._heard, CREDIT_US)
        self._heard = now
        return self._stuck is not None and self._stuck >= STALL_US
