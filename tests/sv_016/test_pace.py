"""A device model that plays exactly what the transport committed to it."""

import asyncio
from bisect import bisect_right
from collections.abc import AsyncIterator, Callable
from itertools import count
from math import inf

import pytest

from mikrobi.media.output.pace import (
    CREDIT_US,
    DEVICE_US,
    LAG_US,
    LATE_US,
    REPORT_US,
    ROUND_US,
    Pace,
)
from mikrobi.media.output.stream import QUIET_US, STALL_US
from mikrobi.sessions.core.ports import Frame
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import Peer
from tests.sv_016.test_output import Exchange

pytestmark = pytest.mark.asyncio


class Late(Clock):
    """Every timer wakes late, unlike the single late wake that we must support."""

    def __init__(self, by: int) -> None:
        super().__init__()
        self.by = by

    async def delay(self, us: int) -> None:
        await super().delay(us + self.by)


class Device(Peer):
    """Packets arrive transit after their commit. Playback starts prime later, also
    after it ran dry, and stops at freeze. speed scales the device clock.
    """

    def __init__(
        self,
        clock: Clock,
        ms: int,
        transit: int = 0,
        prime: int = 0,
        speed: float = 1,
        freeze: float = inf,
    ) -> None:
        super().__init__()
        self.clock, self.ms, self.speed, self.freeze = clock, ms, speed, freeze
        self.transit, self.prime = transit, prime
        self.commits: list[int] = []

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        def took() -> None:
            committed()
            if isinstance(frame, bytes):
                self.commits.append(self.clock.now)

        await super().send(frame, allowed, took)

    def starts(self) -> list[float]:
        starts: list[float] = []
        end = -1.0
        for at in self.commits:
            starts.append(end if at + self.transit <= end else at + self.transit + self.prime)
            end = starts[-1] + self.ms * 1000 / self.speed
        return starts

    def gaps(self) -> list[int]:
        """Packets that arrived after the device ran dry."""
        starts, step = self.starts(), self.ms * 1000 / self.speed
        return [i for i in range(1, len(starts)) if starts[i] - starts[i - 1] > step + 0.01]

    def _played(self, starts: list[float], at: float) -> float:
        at = min(at, self.freeze)
        i = bisect_right(starts, at) - 1
        if i < 0:
            return 0
        return (i + min((at - starts[i]) * self.speed / (self.ms * 1000), 1)) * self.ms * 1000

    def progress(self, at: int, block: int = 1) -> tuple[int, int]:
        """Accepted packets and played samples, counted in finished blocks of ms."""
        accepted = sum(c + self.transit <= at for c in self.commits)
        played = min(int(self._played(self.starts(), at) + 0.01), accepted * self.ms * 1000)
        return accepted, played // (block * 1000) * block * 24

    def peak(self) -> int:
        """Most media in the device at any packet arrival, that packet included."""
        starts, step = self.starts(), self.ms * 1000
        return max(
            round((i + 1) * step - self._played(starts, at + self.transit))
            for i, at in enumerate(self.commits)
        )

    def burst(self) -> int:
        return max(self.commits.count(at) for at in self.commits)


def exchange(
    ms: int,
    clock: Clock | None = None,
    *,
    transit: int = 0,
    prime: int = 0,
    speed: float = 1,
    freeze: float = inf,
) -> tuple[Exchange, Device]:
    clock = clock or Clock()
    device = Device(clock, ms, transit, prime, speed, freeze)
    return Exchange(ms, clock=clock, peer=device), device


async def listen(
    x: Exchange, device: Device, age: int = 0, block: int = 10, late: int = LATE_US
) -> None:
    """Report every 200 ms of device time until the end, some 1 ms or one wake late."""
    for i in count(1):
        jitter = (0, 0, 1_000, late)[i % 4] if i > 1 else 0
        made = i * REPORT_US + device.transit
        await x.clock.advance(made + age + jitter - x.clock.now)
        if x.end is not None:
            return
        assert x.report(*device.progress(made, block))


@pytest.mark.parametrize("ms", [20, 40, 60])
@pytest.mark.parametrize("late", [0, 30_000, LATE_US])
@pytest.mark.parametrize(
    "transit, prime, age, block",
    [
        (0, 0, 0, 1),
        (0, 0, 30_000, 10),
        (0, 60_000, 0, 20),
        (0, 100_000, 0, 1),
        (0, 100_000, 5_000, 10),
        (20_000, 60_000, 10_000, 10),
    ],
)
async def test_healthy_device_never_starves_or_overflows(
    ms: int, late: int, transit: int, prime: int, age: int, block: int
) -> None:
    x, device = exchange(ms, Late(late), transit=transit, prime=prime)
    async with x.session.open():
        await x.start(x.frames(6000 // ms))
        await listen(x, device, age, block)
        assert len(device.commits) == 6000 // ms
        assert not device.gaps() and device.peak() <= DEVICE_US
        # A report that corrects the estimate at the time of a send can add one.
        assert device.commits[:3].count(0) == 2 and device.burst() <= 3


@pytest.mark.parametrize("late", [LATE_US, 100_000])
async def test_late_first_report_does_not_overfill(late: int) -> None:
    """It inflates the measured lag, so later reports seem to show a fast device."""
    x, device = exchange(60, prime=100_000)
    async with x.session.open():
        await x.start(x.frames(100))
        await x.clock.advance(REPORT_US + late)
        assert x.report(*device.progress(REPORT_US, 10))
        while x.end is None:
            await x.clock.advance(REPORT_US - x.clock.now % REPORT_US)
            if x.end is None:
                assert x.report(*device.progress(x.clock.now, 10))
        assert device.peak() <= DEVICE_US


@pytest.mark.parametrize("ms", [20, 40, 60])
@pytest.mark.parametrize("wake", [0, 100_000, 180_000, 240_000, 300_000])
@pytest.mark.parametrize(
    "transit, prime, age",
    [
        (0, 0, 0),
        (0, 0, 100_000),
        (100_000, 0, 0),
        (50_000, 0, 50_000),
        (20_000, 60_000, 20_000),
        (0, 100_000, 0),
    ],
)
async def test_reply_starts_without_a_gap(
    ms: int, wake: int, transit: int, prime: int, age: int
) -> None:
    """Before the first report only elapsed time beyond the allowed lag is credited."""

    class Once(Clock):
        late = 20_000

        async def delay(self, us: int) -> None:
            if self.now + us >= wake and self.late:
                us, self.late = us + self.late, 0
            await super().delay(us)

    x, device = exchange(ms, Once(), transit=transit, prime=prime)
    async with x.session.open():
        await x.start(x.frames(3000 // ms))
        await listen(x, device, age, late=0)
        assert not device.gaps() and device.peak() <= DEVICE_US


@pytest.mark.parametrize("ms", [20, 40, 60])
@pytest.mark.parametrize("lead", [30_000, 190_000, 390_000])
@pytest.mark.parametrize("transit, prime", [(0, 100_000), (100_000, 0), (40_000, 60_000)])
async def test_reports_before_playback_prove_nothing(
    ms: int, lead: int, transit: int, prime: int
) -> None:
    """Reports run from media_begin. After each dry spell the device primes again."""
    x, device = exchange(ms, transit=transit, prime=prime)
    go, resume = asyncio.Event(), asyncio.Event()

    async def source() -> AsyncIterator[bytes]:
        for ready in (go, resume):
            await ready.wait()
            async for frame in x.frames(1200 // ms):
                yield frame

    async with x.session.open():
        await x.start(source())
        for at in sorted([*range(REPORT_US, 6_000_000, REPORT_US), lead, lead + 2_000_000]):
            await x.clock.advance(at - x.clock.now)
            if x.end is not None:
                break
            if at % REPORT_US:
                (resume if go.is_set() else go).set()
                await x.clock.advance(0)
            else:
                assert x.report(*(device.progress(at, 10) if device.commits else (0, 0)))
        assert device.gaps() == [1200 // ms] and device.peak() <= DEVICE_US


@pytest.mark.parametrize("ms", [20, 40, 60])
@pytest.mark.parametrize("freeze", [610_000, 700_000, 930_000, 999_000])
async def test_stalled_peer_beside_a_healthy_one(ms: int, freeze: int) -> None:
    clock = Clock()
    x, healthy = exchange(ms, clock)
    y, stalled = exchange(ms, clock, prime=60_000, freeze=freeze)
    async with x.session.open(), y.session.open():
        await x.start(x.frames(200))
        await y.start(y.frames(200))
        sent = progressed = 0
        while y.session.live(y.token):
            await clock.advance(REPORT_US)
            assert x.report(*healthy.progress(clock.now, 10))
            if clock.now > freeze + 2 * REPORT_US:
                # The previous report had shown the stall. Nothing followed it.
                assert len(stalled.commits) == sent
            sent = len(stalled.commits)
            if clock.now < freeze + REPORT_US:
                progressed = clock.now
            if y.session.live(y.token):
                taken = y.report(*stalled.progress(clock.now, 10))
                assert taken is y.session.live(y.token)
        await settle()
        # One period of media can follow the last report before the stall shows.
        assert stalled.peak() <= 420_000
        assert stalled.sent[-1] == "timeout"
        assert clock.now == progressed + 1_000_000
        assert not healthy.gaps() and healthy.peak() <= DEVICE_US


@pytest.mark.parametrize("ms, silent, most", [(20, 20, 21), (40, 10, 10), (60, 6, 7)])
@pytest.mark.parametrize("reports", [False, True])
async def test_device_that_never_starts(ms: int, silent: int, most: int, reports: bool) -> None:
    x, device = exchange(ms, freeze=0)
    third = 2 * ms * 1000 - max(ms * 1000, LATE_US)
    async with x.session.open():
        await x.start(x.frames(1000))
        assert device.commits == [0, 0]
        # Accepted packets do not extend the second that starts with the first report.
        limit = REPORT_US + STALL_US if reports else QUIET_US
        while x.clock.now < limit - REPORT_US:
            await x.clock.advance(REPORT_US)
            if reports:
                assert x.report(*device.progress(x.clock.now, 10))
        await x.clock.advance(REPORT_US - 1)
        assert device.commits[2:4] == [third, third + ms * 1000]
        assert x.session.live(x.token)
        await x.clock.advance(1)
        if reports:
            assert not x.report(*device.progress(x.clock.now, 10))
            await settle()
        assert device.sent[-1] == "timeout"
        assert not x.session.live(x.token) and not x.session.output_depth
        assert len(device.commits) <= most if reports else len(device.commits) == silent
        assert device.peak() <= DEVICE_US - ROUND_US + (
            REPORT_US if reports else CREDIT_US - LAG_US
        )


@pytest.mark.parametrize("ms", [20, 40, 60])
async def test_last_report_vouches_for_one_period_only(ms: int) -> None:
    x, device = exchange(ms, freeze=601_000)
    async with x.session.open():
        await x.start(x.frames(1000))
        for _ in range(3):
            await x.clock.advance(REPORT_US)
            assert x.report(*device.progress(x.clock.now, 10))
        await x.clock.advance(QUIET_US - 1)
        assert x.session.live(x.token)
        assert REPORT_US < device.peak() <= DEVICE_US - ROUND_US + CREDIT_US


@pytest.mark.parametrize("ms, spare", [(20, 5_000), (60, 60_000)])
@pytest.mark.parametrize("drain", [False, True])
async def test_startup_clock_begins_at_commit(ms: int, spare: int, drain: bool) -> None:
    x, device = exchange(ms)
    gate = device.drained if drain else device.ready
    async with x.session.open():
        gate.clear()
        await x.start(x.frames(10))
        release = ms * 1000 - 1
        await x.clock.advance(release)
        assert len(device.commits) == drain
        gate.set()
        await x.clock.advance(spare)
        assert device.burst() <= 2
        if not drain:
            assert device.commits == [release] * 2
        await x.clock.advance(ms * 1000)
        assert len(device.commits) >= 3 and device.burst() <= 2


async def test_queue_holds_two_packets_behind_a_blocked_writer() -> None:
    x, device = exchange(20)
    device.ready.clear()
    async with x.session.open():
        await x.start(x.frames(10))
        await x.clock.advance(249_999)
        assert x.session.output_depth == 2 and len(x.packets) == 2 and x.pulled == 3


async def test_provider_pause_restarts_with_a_pair() -> None:
    x, device = exchange(20)
    resume = asyncio.Event()

    async def paused() -> AsyncIterator[bytes]:
        async for frame in x.frames(3):
            yield frame
        await resume.wait()
        async for frame in x.frames(5):
            yield frame

    async with x.session.open():
        await x.start(paused())
        await x.clock.advance(REPORT_US)
        assert x.report(3, 1440)
        await x.clock.advance(1_500_000)
        now = x.clock.now
        resume.set()
        await x.clock.advance(50_000)
        assert device.commits == [0, 0, 5_000, now, now, now + 5_000, now + 25_000, now + 45_000]


async def test_late_wake_keeps_the_media_clock() -> None:
    class Once(Clock):
        async def delay(self, us: int) -> None:
            await super().delay(us + 80_000 if 100_000 < self.now < 120_000 else us)

    x, device = exchange(20, Once())
    async with x.session.open():
        await x.start(x.frames(40))
        await x.clock.advance(300_000)
        assert device.burst() == 2
        # Behind by a whole gap, it restarts from dry and does not replay missed ticks.
        assert len(device.gaps()) == 1
        assert device.peak() <= 80_000


async def test_paused_device_holds_sending_back() -> None:
    x, device = exchange(20)
    async with x.session.open():
        await x.start(x.frames(60))
        await x.clock.advance(REPORT_US)
        assert x.report(12, 4800)
        await x.clock.advance(REPORT_US)
        sent = len(device.commits)
        assert sent == 23
        assert x.report(16, 7200, 20)  # Played 100 ms of 200, 160 ms wait or are in transit.
        # Without the pause the next packet was due after 5 ms.
        await x.clock.advance(45_000 - 1)
        assert len(device.commits) == sent
        await x.clock.advance(1)
        assert len(device.commits) == sent + 1


@pytest.mark.parametrize("ms", [20, 60])
async def test_fast_device_clock_is_followed(ms: int) -> None:
    x, device = exchange(ms, transit=10_000, speed=1.002)
    async with x.session.open():
        await x.start(x.frames(60_000 // ms))
        await listen(x, device, 10_000)
        assert not device.gaps() and device.burst() == 2


@pytest.mark.parametrize("ms", [20, 60])
async def test_slow_device_clock_stays_inside_the_limit(ms: int) -> None:
    x, device = exchange(ms, prime=60_000, speed=0.995)
    async with x.session.open():
        await x.start(x.frames(60_000 // ms))
        await listen(x, device)
        assert not device.gaps() and device.peak() <= DEVICE_US


@pytest.mark.parametrize("ready", [0, 12_000])
async def test_commit_is_dated_while_the_provider_is_slow(ready: int) -> None:
    """A late next chunk must not make the device look fuller than it is."""
    x, device = exchange(20)
    release = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        async for frame in x.frames(1):
            yield frame
        await release.wait()
        async for frame in x.frames(4):
            yield frame

    async with x.session.open():
        device.ready.clear()
        await x.start(slow())
        await x.clock.advance(ready)
        device.ready.set()
        await x.clock.advance(100_000 - ready)
        release.set()
        await x.clock.advance(5_000)
        assert device.commits == [ready, 100_000, 100_000, 105_000]


async def test_report_reveals_an_unseen_commit() -> None:
    x, device = exchange(20)
    device.ready.clear()
    async with x.session.open():
        await x.start(x.frames(10))
        await x.clock.advance(1_000)
        device.ready.set()
        await x.clock.advance(0)
        assert device.commits == [1_000, 1_000]
        assert x.report(2, 0, 40)  # Before the next poll of the writer.
        await x.clock.advance(5_000)
        assert device.commits[2:] == [6_000]


async def test_all_delays_together_during_startup() -> None:
    """Second chunk late, controls queued just ahead of it and every wake late."""
    x, device = exchange(20, Late(LATE_US))
    second = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        async for frame in x.frames(1):
            yield frame
        await second.wait()
        assert x.session.send(x.token, "cue") and x.session.send(x.token, "cue")
        async for frame in x.frames(20):
            yield frame

    async with x.session.open():
        await x.start(slow())
        await x.clock.advance(15_000)
        second.set()
        await x.clock.advance(REPORT_US)
        assert device.commits[:3] == [0, 15_000, 15_000]
        assert len(device.commits) > 10 and not device.gaps()


async def test_control_near_the_startup_limit_does_not_wait_for_a_report() -> None:
    x, device = exchange(20)
    async with x.session.open():
        await x.start(x.frames(50))
        await x.clock.advance(184_000)
        assert len(device.commits) == 11
        device.ready.clear()
        assert x.session.send(x.token, "cue")
        await x.clock.advance(5_000)
        device.ready.set()
        await x.clock.advance(5_000)
        assert device.sent[-2] == "cue" and len(device.commits) == 12


async def test_estimate_bounds() -> None:
    # A correction admits one pair, however far the device ran ahead.
    pace = Pace(20_000)
    pace.commit(5, 0)
    pace.report(5, 10_000, 10_000)
    pace.commit(10, 10_000)
    pace.report(10, 200_000, 50_000)
    assert pace.wait(0, 50_000) == pace.wait(1, 50_000) == 0 < (pace.wait(2, 50_000) or 0)

    # An idle report cannot measure transit. The next one can.
    pace = Pace(60_000)
    pace.commit(2, 0)
    pace.report(2, 120_000, 1_000_000)
    pace.commit(4, 1_000_000)
    pace.report(4, 130_000, 1_010_000)
    pace.commit(5, 1_060_000)
    pace.report(5, 180_000, 1_060_000)
    assert pace.wait(0, 1_060_000) == 60_000

    # Long after the last report nothing vouches for playback. Each packet counts in full.
    pace = Pace(20_000)
    pace.commit(2, 0)
    pace.report(2, 40_000, 200_000)
    pace.commit(7, 5_000_000)
    assert pace.wait(0, 6_000_000) == 0
    pace.commit(8, 5_000_000)
    assert pace.wait(0, 6_000_000) is None

    # Before the first report, queued packets count and credit ends after one period.
    pace = Pace(60_000)
    pace.commit(5, 0)
    assert pace.wait(0, 400_000) == 0
    assert pace.wait(1, 400_000) is None


async def test_report_while_priming_keeps_the_lag_allowance() -> None:
    pace = Pace(60_000)
    pace.commit(7, 0)
    pace.report(2, 0, 10_000)
    assert pace.wait(0, 400_000) is None


async def test_first_report_wakes_the_sender_without_a_timer() -> None:
    """At 60 ms the startup credit ends 10 ms after this report arrives."""
    x, device = exchange(60, Late(30_000), transit=100_000)
    async with x.session.open():
        await x.start(x.frames(20))
        await x.clock.advance(350_000)
        assert len(device.commits) == 6
        assert x.report(*device.progress(300_000, 10))
        await x.clock.advance(5_000)
        assert len(device.commits) == 7 and not device.gaps()


async def test_full_or_stopped_device_stops_us_until_a_report() -> None:
    pace = Pace(20_000)
    pace.commit(12, 0)
    pace.report(12, 0, 200_000)
    assert pace.wait(0, 480_000) is None  # Full.
    pace.report(12, 100_000, 400_000)
    assert pace.wait(0, 480_000) == 0
    pace.report(12, 100_000, 410_000)
    assert pace.wait(0, 480_000) == 0  # A repeat proves nothing.
    pace.report(12, 100_000, 610_000)
    assert pace.wait(0, 800_000) is None  # Stopped with 140 ms.
    pace.report(12, 240_000, 810_000)
    assert pace.wait(0, 810_000) == 0
    pace.report(12, 240_000, 1_010_000)
    assert pace.wait(0, 1_010_000) == 0  # Dry, not stopped.


async def test_accepting_without_playing_is_no_progress() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(100))
        await x.clock.advance(200_000)
        assert x.report(5, 0)  # Priming.
        await x.clock.advance(200_000)
        assert x.report(6, 480)
        await x.clock.advance(200_000)
        assert x.report(9, 480)
        for accepted in (10, 11, 12):
            await x.clock.advance(200_000)
            assert x.report(accepted, 480)
        await x.clock.advance(200_000)
        assert not x.report(12, 480)
        await settle()
        assert x.peer.sent[-1] == "timeout"
