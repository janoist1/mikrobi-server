"""A device model that plays exactly what the transport committed to it."""

import asyncio
from collections.abc import AsyncIterator, Callable
from itertools import cycle

import pytest

from mikrobi.media.output.pace import DEVICE_US, LAG_US, LATE_US, REPORT_US, Pace
from mikrobi.sessions.core.ports import Frame
from tests.harness.clock import Clock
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
    """Packets arrive transit after their commit. Playback starts prime later and
    runs dry for real. speed scales the device clock.
    """

    def __init__(
        self, clock: Clock, ms: int, transit: int = 0, prime: int = 0, speed: float = 1
    ) -> None:
        super().__init__()
        self.clock, self.ms, self.speed = clock, ms, speed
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
        end: float = self.commits[0] + self.transit + self.prime
        for at in self.commits:
            starts.append(max(end, at + self.transit))
            end = starts[-1] + self.ms * 1000 / self.speed
        return starts

    def gaps(self) -> list[int]:
        """Packets that arrived after the device ran dry."""
        starts, step = self.starts(), self.ms * 1000 / self.speed
        return [i for i in range(1, len(starts)) if starts[i] - starts[i - 1] > step + 0.01]

    def progress(self, at: int, whole: bool = False) -> tuple[int, int]:
        """Accepted packets and played samples, optionally in whole frames."""
        accepted = sum(c + self.transit <= at for c in self.commits)
        played = 0
        for start in self.starts()[:accepted]:
            part = min(max((at - start) * self.speed, 0), self.ms * 1000)
            played += int(part * 24 / 1000) if part == self.ms * 1000 or not whole else 0
        return accepted, played

    def depth(self) -> int:
        """Media time in the device."""
        accepted, played = self.progress(self.clock.now)
        return accepted * self.ms * 1000 - played * 1000 // 24

    def burst(self) -> int:
        return max(self.commits.count(at) for at in self.commits)


def exchange(
    ms: int, clock: Clock | None = None, *, transit: int = 0, prime: int = 0, speed: float = 1
) -> tuple[Exchange, Device]:
    clock = clock or Clock()
    device = Device(clock, ms, transit, prime, speed)
    return Exchange(ms, clock=clock, peer=device), device


@pytest.mark.parametrize("ms", [20, 40, 60])
@pytest.mark.parametrize("late", [0, 30_000, LATE_US])
@pytest.mark.parametrize(
    "transit, prime, age, whole",
    [
        (0, 0, 0, False),
        (0, 0, 40_000, True),
        (0, 100_000, 5_000, True),
        (100_000, 0, 20_000, True),
    ],
)
async def test_continuous_stream_never_starves(
    ms: int, late: int, transit: int, prime: int, age: int, whole: bool
) -> None:
    x, device = exchange(ms, Late(late), transit=transit, prime=prime)
    count = 6000 // ms
    # The reviewed counterexample had reports at 200, 400 and 601 ms.
    periods = cycle([REPORT_US, REPORT_US, REPORT_US + 1_000, REPORT_US + LATE_US])
    async with x.session.open():
        await x.start(x.frames(count))
        while x.end is None:
            await x.clock.advance(next(periods))
            assert device.depth() <= DEVICE_US
            assert x.report(*device.progress(x.clock.now - age, whole))
        assert len(device.commits) == count
        assert not device.gaps() and device.burst() == 2


async def test_stalled_peer_beside_a_healthy_one() -> None:
    clock = Clock()
    x, healthy = exchange(60, clock)
    y, stalled = exchange(60, clock)
    async with x.session.open(), y.session.open():
        await x.start(x.frames(100))
        await y.start(y.frames(100))
        await clock.advance(REPORT_US)
        frozen = stalled.progress(clock.now)
        for _ in range(5):
            assert x.report(*healthy.progress(clock.now))
            if y.session.live(y.token):
                # Repeats show that the device lives, not that it plays.
                assert y.report(*frozen)
            await clock.advance(REPORT_US)
        assert stalled.sent[-1] == "timeout"
        assert y.session.trace.counters["timeouts"] == 1
        # The stall is visible only in the next report. Nothing follows after it.
        assert len(stalled.commits) * 60_000 <= frozen[1] * 1000 // 24 + DEVICE_US + REPORT_US
        assert x.session.live(x.token) and not healthy.gaps()


@pytest.mark.parametrize("ms, most", [(20, 23), (40, 11), (60, 7)])
async def test_startup_pressure_and_silent_peer(ms: int, most: int) -> None:
    x, device = exchange(ms)
    third = 2 * ms * 1000 - max(ms * 1000, LATE_US)
    async with x.session.open():
        await x.start(x.frames(1000))
        assert device.commits == [0, 0]
        await x.clock.advance(999_999)
        assert device.commits[2:4] == [third, third + ms * 1000]
        assert len(device.commits) == most and x.pulled == most + 1
        assert x.session.live(x.token)
        await x.clock.advance(1)
        assert device.sent[-1] == "timeout"
        assert not x.session.live(x.token) and not x.session.output_depth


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
        assert device.depth() <= 60_000


async def test_paused_device_holds_sending_back() -> None:
    x, device = exchange(20)
    async with x.session.open():
        await x.start(x.frames(60))
        await x.clock.advance(REPORT_US)
        assert x.report(12, 4800)
        await x.clock.advance(REPORT_US)
        sent = len(device.commits)
        assert sent == 23
        assert x.report(sent, 4800, 240)  # 200 ms without playback.
        # 180 ms are certain after one frame of rounding and the jitter allowance.
        await x.clock.advance(180_000 - LATE_US - 1)
        assert len(device.commits) == sent
        await x.clock.advance(1)
        assert len(device.commits) == sent + 1


@pytest.mark.parametrize("ms", [20, 60])
async def test_fast_device_clock_is_followed(ms: int) -> None:
    x, device = exchange(ms, transit=30_000, speed=1.002)
    async with x.session.open():
        await x.start(x.frames(60_000 // ms))
        while x.end is None:
            await x.clock.advance(REPORT_US)
            assert x.report(*device.progress(x.clock.now - 30_000, whole=True))
        assert not device.gaps() and device.burst() == 2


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
        await x.clock.advance(4_000)
        assert device.commits[2:] == [5_000]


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


async def test_estimate_bounds() -> None:
    # A correction admits one pair, however far the device ran ahead.
    pace = Pace(20_000)
    pace.commit(5, 0)
    pace.report(0, 0)
    pace.commit(10, 0)
    pace.report(200_000, 50_000)
    assert pace.wait(0, 50_000) == pace.wait(1, 50_000) == 0 < pace.wait(2, 50_000)

    # A device that started very late is not mistaken for a slow network.
    pace = Pace(20_000)
    pace.commit(12, 0)
    pace.report(0, 230_000)
    full = 230_000 + 240_000 - LAG_US - 20_000 - 60_000
    assert pace.wait(0, 230_000) == full - LATE_US - 230_000

    # An idle report cannot measure transit. The next one can.
    pace = Pace(60_000)
    pace.commit(2, 0)
    pace.report(120_000, 1_000_000)
    pace.commit(4, 1_000_000)
    pace.report(130_000, 1_010_000)
    assert pace.wait(1, 1_010_000) == 50_000

    # Queued packets count against the window of a silent peer.
    pace = Pace(60_000)
    pace.commit(6, 0)
    assert pace.wait(0, 400_000) == 0
    assert pace.wait(1, 400_000) == REPORT_US
