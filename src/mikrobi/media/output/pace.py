"""Bounded estimate of the audio a device still holds. Pure, no clock and no I/O."""

# One 20 ms late timer wake, one 10 ms ready-queue pass and 5 ms to encode and dispatch.
LATE_US = 35_000
# Negotiated device download limit and playout report period.
DEVICE_US = 240_000
REPORT_US = 200_000
# Report jitter. Two 60 ms packets, one frame of rounding and this fit DEVICE_US.
JITTER_US = 60_000
# The longest priming. A first report further behind means a device that started late.
LAG_US = 100_000


class Pace:
    """Pre: monotonic times and counts. Commits are transport commits, never enqueues.

    dry estimates when a packet committed now would come too late for gapless
    playback. It starts from the first commit as if playback began at once. A report
    gives the same moment, too high by a lag: transit both ways, priming and up to
    one frame of rounding. The first report during playback measures it. Rounding can
    hide a fast device clock for a whole frame, so dry stays one frame below the
    reported moment. It moves up only beyond jitter, when the device pauses or stalls.

    Inv: a packet is due when dry leaves low, so one late wake cannot starve the
    device. From dry, at start or after a pause, that admits exactly two packets
    at once. Media beyond the last reported sample stays within WINDOW_US, so a
    silent peer stops us, while a peer that reports in time never waits for it.
    """

    WINDOW_US = DEVICE_US + REPORT_US + LATE_US

    def __init__(self, step: int) -> None:
        self._step = step
        self._low = max(step, LATE_US)
        self._packets = self._played = self._dry = 0
        self._lag: int | None = None

    def commit(self, packets: int, now: int) -> None:
        """Take the total number of packets known to be committed by now."""
        if packets > self._packets:
            self._dry = max(self._dry, now) + (packets - self._packets) * self._step
            self._packets = packets

    def report(self, played: int, now: int) -> None:
        """Take the media time played, after the commits it confirms."""
        self._played = played
        latest = now + self._packets * self._step - played
        if self._lag is None:
            if self._dry <= now:
                return  # Idle. The device may have run dry long before.
            self._lag = min(max(latest - self._dry, 0), LAG_US)
        latest -= self._lag + self._step
        self._dry = max(min(self._dry, latest), latest - JITTER_US)

    def wait(self, queued: int, now: int) -> int:
        """Time until the next packet is due behind queued uncommitted frames."""
        behind = queued * self._step
        if (self._packets + 1) * self._step + behind - self._played > self.WINDOW_US:
            return REPORT_US
        return max(max(self._dry - now, 0) + behind - self._low, 0)
