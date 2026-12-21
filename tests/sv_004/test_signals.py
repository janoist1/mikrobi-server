"""Contract: no signal is lost or doubled, and the hard exit is armed without the loop."""

import asyncio
import os
import signal
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import pytest

from mikrobi.runtime.config import RuntimeConfig
from mikrobi.runtime.lifecycle import AdmissionClosed
from mikrobi.runtime.service import EXIT_CLEAN, EXIT_CUT_SHORT, Service
from mikrobi.runtime.signals import StopRelay

from .conftest import Events, RunVirtual, VirtualLoop


@pytest.fixture
def armed() -> list[float]:
    return []


def loop_clock() -> float:
    try:
        return asyncio.get_running_loop().time()
    except RuntimeError:
        return 0.0  # Virtual time starts with the loop.


@pytest.fixture
def relay(armed: list[float]) -> StopRelay:
    relay = StopRelay(armed.append, 7, loop_clock)
    relay.install()
    return relay


def test_signals_before_the_loop_are_delivered_once_connected(
    relay: StopRelay, armed: list[float], virtual: RunVirtual
) -> None:
    delivered: list[float] = []
    os.kill(os.getpid(), signal.SIGTERM)
    os.kill(os.getpid(), signal.SIGINT)
    assert armed == [7]  # At once and only for the first signal, with no loop running.

    async def scenario() -> None:
        relay.connect(delivered.append)
        assert len(delivered) == 2
        await asyncio.sleep(1)
        assert len(delivered) == 2
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(1)
        assert delivered == [0, 0, 1]  # The times of receipt.

    virtual(scenario())
    os.kill(os.getpid(), signal.SIGTERM)  # The loop is closed now.
    assert len(delivered) == 3
    assert armed == [7]


def test_receipt_is_the_time_before_the_timer_is_armed(virtual: RunVirtual) -> None:
    clock = [10.0]

    def arm_slowly(_seconds: float) -> None:
        clock[0] += 0.07

    relay = StopRelay(arm_slowly, 7, lambda: clock[0])
    relay.receive(signal.SIGTERM, None)
    delivered: list[float] = []

    async def scenario() -> None:
        relay.connect(delivered.append)

    virtual(scenario())
    assert delivered == [10.0]


def test_pending_signal_closes_admission_before_the_loop_sees_it(
    relay: StopRelay, virtual: RunVirtual
) -> None:
    async def work() -> None:
        pass

    async def scenario() -> int:
        service = Service(RuntimeConfig(), relay.pending)
        relay.connect(service.request_stop)
        running = asyncio.create_task(service.run())
        await asyncio.sleep(0)
        assert service.ready
        os.kill(os.getpid(), signal.SIGTERM)
        # No await since the signal, so the loop has delivered nothing.
        assert not service.ready
        with pytest.raises(AdmissionClosed):
            service.admit(work)
        return await running

    assert virtual(scenario()) == EXIT_CLEAN


@pytest.mark.parametrize(
    ("stall", "cut_at"),
    [
        (0.03, 0.05),  # The deadline counts from the signal and not from its delivery.
        (0.08, 0.08),  # Overdue at delivery.
        (0.12, 0.12),  # The work was due as well, but after the deadline.
    ],
)
def test_loop_stall_does_not_extend_the_drain(
    relay: StopRelay, virtual: RunVirtual, stall: float, cut_at: float
) -> None:
    ended: list[float] = []

    async def work() -> None:
        try:
            await asyncio.sleep(0.1)
        finally:
            ended.append(loop_clock())

    async def scenario() -> int:
        service = Service(RuntimeConfig(drain_seconds=0.05), relay.pending)
        relay.connect(service.request_stop)
        running = asyncio.create_task(service.run())
        await asyncio.sleep(0)
        service.admit(work)
        await asyncio.sleep(0)
        os.kill(os.getpid(), signal.SIGTERM)
        loop = asyncio.get_running_loop()
        assert isinstance(loop, VirtualLoop)
        loop.clock.now += stall
        return await running

    assert virtual(scenario()) == EXIT_CUT_SHORT
    assert ended == [pytest.approx(cut_at)]


def test_signal_during_listener_startup_never_reports_ready(
    relay: StopRelay, virtual: RunVirtual, events: Events, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def interrupted(_port: int | None, _ready: Callable[[], bool]) -> AsyncIterator[None]:
        os.kill(os.getpid(), signal.SIGTERM)
        yield

    monkeypatch.setattr("mikrobi.runtime.service.listening", interrupted)

    async def scenario() -> int:
        service = Service(RuntimeConfig(), relay.pending)
        relay.connect(service.request_stop)
        return await service.run()

    assert virtual(scenario()) == EXIT_CLEAN
    assert [event["state"] for event in events()] == ["draining", "stopped"]


def test_second_signal_cancels_stuck_work(
    relay: StopRelay, armed: list[float], virtual: RunVirtual
) -> None:
    async def stuck() -> None:
        await asyncio.sleep(3600)

    async def scenario() -> tuple[int, float]:
        service = Service(RuntimeConfig(drain_seconds=30))
        relay.connect(service.request_stop)
        running = asyncio.create_task(service.run())
        await asyncio.sleep(0)
        service.admit(stuck)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(1)
        assert not running.done()
        os.kill(os.getpid(), signal.SIGINT)
        return await running, asyncio.get_running_loop().time()

    assert virtual(scenario()) == (EXIT_CUT_SHORT, pytest.approx(1))
    assert armed == [7]
