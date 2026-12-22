"""Bounded estimates of the audio a device still holds. Pure, no clock and no I/O."""

# One 20 ms late timer wake, one 10 ms ready-queue pass and 5 ms to encode and dispatch.
LATE_US = 35_000
# Hard download limit of the device and its playout report period.
DEVICE_US = 240_000
REPORT_US = 200_000
JITTER_US = 60_000
# The device counts finished 10 ms blocks at each 10 ms pump. Until then a played
# block still occupies its pool.
ROUND_US = 20_000
# Longest round trip plus priming, so the latest start after a commit to a dry device.
LAG_US = 100_000
# One report vouches for playback until the next one can have arrived.
CREDIT_US = REPORT_US + JITTER_US + LATE_US


class Pace:
    """Pre: monotonic times and counts. Commits are transport commits, never enqueues.

    Two bounds on the last moment when a commit continues playback without a gap.
    dry assumes that playback began with the first commit. late assumes LAG_US
    more until a report shows that playback began, and then takes the last report
    as if it were current, so transit and rounding only make it later.

    Inv: a packet is due when dry leaves low, so one late wake cannot starve the
    device. From dry, at start or after a pause, that admits exactly two packets
    at once. By late, no packet exceeds DEVICE_US on a device that kept playing.
    Playback is assumed for CREDIT_US after the first commit or the last report. A
    report of a full or stopped device stops us until a later one shows room.
    """

    def __init__(self, step: int) -> None:
        self._step = step
        self._low = max(step, LATE_US)
        self._packets = self._played = self._stock = 0
        self._dry = self._late = self._base = 0
        self._lag: int | None = None
        self._at: int | None = None
        self._held = False

    def commit(self, packets: int, now: int) -> None:
        """Take the total number of packets known to be committed by now."""
        if packets > self._packets:
            media = (packets - self._packets) * self._step
            if self._at is None:
                self._at = now
            begun = self._credited(now)
            if self._dry <= now:  # The device may have to prime again.
                self._base = self._packets * self._step
                begun += LAG_US
            self._dry = max(self._dry, now) + media
            self._late = max(self._late, begun) + media
            self._packets = packets

    def report(self, accepted: int, played: int, now: int) -> None:
        """Take accepted packets and played media time, after the commits they confirm."""
        stock = accepted * self._step - played
        # Two reports in quick succession prove nothing about playback.
        stopped = (
            self._at is not None
            and now - self._at > REPORT_US // 2
            and self._stock > 0
            and played == self._played
        )
        self._held = stopped or stock >= DEVICE_US
        self._at, self._played, self._stock = now, played, stock
        late = now + self._packets * self._step - played
        if played <= self._base:
            self._late = max(self._late, late)
            return  # Still priming, or sent before the last start.
        self._late = late
        if self._lag is None:
            if self._dry <= now:
                return  # Idle. The device may have run dry long before.
            # Transit both ways, priming and rounding, constant in a steady stream.
            # Rounding can hide a fast device clock, so keep that much more in store.
            spare = max(LATE_US + ROUND_US - self._low, 0)
            self._lag = self._late - self._dry + spare
        latest = self._late - self._lag
        self._dry = max(min(self._dry, latest), latest - JITTER_US)

    def _credited(self, now: int) -> int:
        return now if self._at is None else min(now, self._at + CREDIT_US)

    def wait(self, queued: int, now: int) -> int | None:
        """Time until the next packet is due behind queued uncommitted frames.
        None if only a report can make room.
        """
        behind = queued * self._step
        due = max(self._dry - now, 0) + behind - self._low
        now = self._credited(now)
        full = max(self._late - now, 0) + behind + self._step + ROUND_US - DEVICE_US
        if self._held or (self._at is not None and now + full > self._at + CREDIT_US):
            return None
        return max(due, full, 0)
