"""A quiet network is not a dead device. Virtual time, the real session and writer."""

import asyncio
from collections import deque

import pytest

from mikrobi.media.output.stream import QUIET_US, STALL_US
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import settle
from tests.sv_016.test_output import Exchange, source

pytestmark = pytest.mark.asyncio

TICK_US = 10_000
REPORT_US = 200_000
HOLD_US = 200_000  # How long the robot holds media for a prime.
WINDOW_MS = 240


class Robot:
    """Plays 10 ms blocks and reports every 200 ms, also when it is dry.

    In a pause nothing passes in either direction. Then everything arrives in order, at once.
    """

    def __init__(self, x: Exchange, pause: tuple[int, int] = (0, 0)) -> None:
        self.x = x
        self.pause = pause
        self.dead = False
        self.accepted = self.played = 0
        self.ended = False
        self.held_since: int | None = None
        self.playing = False
        self.reports: deque[tuple[int, int, int, bool]] = deque()
        self.sent: list[tuple[int, int]] = []  # When, and how many packets by then.
        self.peak = 0

    def quiet(self) -> bool:
        return self.pause[0] <= self.x.clock.now < self.pause[1]

    def valid(self) -> int:
        """A padded frame plays only once media_end says how much of it is real."""
        packets = self.x.packets[: self.accepted]
        return sum(p.valid_samples for p in packets if not p.padded or self.ended)

    def receive(self) -> None:
        sent = self.x.peer.sent
        accepted = sum(isinstance(frame, bytes) for frame in sent)
        if accepted > self.accepted and self.played == self.valid():
            self.held_since = self.x.clock.now
        self.accepted, self.ended = accepted, "media_end" in sent
        self.peak = max(self.peak, self.valid() - self.played)

    def play(self) -> None:
        held = self.valid() - self.played
        if not held:
            self.playing = False
        elif not self.playing and self.held_since is not None:
            full = held >= 2 * self.x.fmt.samples or self.ended
            self.playing = full or self.x.clock.now - self.held_since >= HOLD_US
        if self.playing and not self.dead:
            self.played += min(240, held)

    async def run(self, until: int) -> None:
        """Up to a time, the end of the reply or the end of the turn."""
        x = self.x
        while x.clock.now < until and x.result is None and x.session.live(x.token):
            await x.clock.advance(TICK_US)
            if not self.quiet():
                self.receive()
            self.play()
            drained = self.ended and self.played == self.valid()
            if x.clock.now % REPORT_US == 0 or drained:
                queued = (self.accepted * x.fmt.samples - self.played) // 24
                self.reports.append((self.accepted, self.played, 0 if drained else queued, drained))
            while self.reports and not self.quiet() and x.session.live(x.token):
                x.report(*self.reports.popleft())
            await settle()
            self.sent.append((x.clock.now, len(x.packets)))

    def sent_by(self, at: int) -> int:
        return max((packets for when, packets in self.sent if when <= at), default=0)


@pytest.mark.parametrize("start", [30_000, 210_000, 500_000, 1_390_000])
@pytest.mark.parametrize("length", [500_000, 1_200_000, 3_000_000, 9_500_000])
@pytest.mark.parametrize("ms", [20, 60])
async def test_a_pause_costs_time_and_no_sample(ms: int, length: int, start: int) -> None:
    x = Exchange(ms)
    samples = 48_000 + 100  # 2 s and a padded frame.
    async with x.session.open():
        await x.start(source(*(bytes(9_600) for _ in range(10)), bytes(200)))
        robot = Robot(x, (start, start + length))
        await robot.run(20_000_000)
        assert x.result == samples and robot.played == samples
        assert [p.seq for p in x.packets] == list(range(len(x.packets)))
        assert "timeout" not in x.peer.sent and "timeouts" not in x.session.trace.counters


@pytest.mark.parametrize("ms", [20, 60])
async def test_no_burst_after_a_pause(ms: int) -> None:
    x = Exchange(ms)
    async with x.session.open():
        await x.start(x.frames(4_000 // ms))
        robot = Robot(x, (1_010_000, 4_010_000))
        await robot.run(4_000_000)
        under_way = len(x.packets)
        assert robot.sent_by(1_500_000) == under_way  # It stops soon and stays silent.
        robot.peak = 0
        await robot.run(20_000_000)
        assert x.result is not None
        waiting = (under_way - robot.sent_by(1_000_000)) * ms
        assert robot.peak <= max(WINDOW_MS, waiting + ms) * 24


@pytest.mark.parametrize("alive_us", [0, 610_000])
async def test_a_dead_device_ends_the_turn_in_a_second(alive_us: int) -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(200))
        robot = Robot(x)
        await robot.run(alive_us)
        robot.dead = True
        died = x.clock.now
        await robot.run(20_000_000)
        assert STALL_US - REPORT_US <= x.clock.now - died <= STALL_US + REPORT_US
        assert x.peer.sent.count("timeout") == 1
        assert x.session.trace.counters["timeouts"] == 1


async def test_the_first_late_report_proves_nothing() -> None:
    """It can repeat the count from before the pause, because the robot then played on unheard."""
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(200))
        assert x.report(2, 0, 40)
        await x.clock.advance(3_000_000)
        assert x.report(2, 0, 40)
        assert x.report(2, 960)
        await settle()
        assert x.session.live(x.token) and len(x.packets) > 2


async def test_only_the_downlink_is_quiet() -> None:
    """Reports go on, but the robot has played all it has, or holds a frame for media_end."""
    x = Exchange()
    async with x.session.open():
        await x.start(source(bytes(960 + 200)))
        for _ in range(45):
            await x.clock.advance(REPORT_US)
            assert x.report(2, 480, 20)
        assert x.session.live(x.token)
        await x.drain()


async def test_a_packet_that_arrives_late_renews_the_limit() -> None:
    """The robot holds a first packet for its prime, so the sound comes a little later."""
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(200))
        await x.clock.advance(QUIET_US - 1)
        assert x.report(1, 0, 20)
        await x.clock.advance(2 * REPORT_US)
        assert x.report(2, 480, 20)


async def test_a_pause_over_the_limit_cancels_once() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(200))
        assert x.report(1, 240, 10)
        await x.clock.advance(QUIET_US - 1)
        assert x.session.live(x.token)
        await x.clock.advance(1)
        assert x.peer.sent.count("timeout") == 1
        assert not x.report(2, 960)
        await x.clock.advance(500_000)
        assert x.peer.sent.count("timeout") == 1
        assert x.session.trace.counters["timeouts"] == 1


async def test_a_cancel_in_a_pause_is_immediate_and_the_next_turn_plays() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(200))
        assert x.report(1, 240, 10)
        await x.clock.advance(3_000_000)
        now, packets = x.clock.now, len(x.packets)
        assert x.session.peer_cancel(x.turn, "ack")
        await settle()
        assert x.clock.now == now and x.peer.sent[-1] == "ack"
        assert await x.session.settled()
        old, token = x.output, x.token
        begun = asyncio.Event()

        async def following(turn: Fence) -> str:
            begun.set()
            return "next"

        x.session.start(2, following, "failure")
        await settle()
        assert begun.is_set() and x.peer.sent[-1] == "next"
        assert not old.playout(token, 2, 960, 0, False) and len(x.packets) == packets
