"""Contract: no signal is lost or doubled, and the hard exit is armed without the loop."""

import asyncio
import os
import signal

import pytest

from mikrobi.runtime.config import RuntimeConfig
from mikrobi.runtime.service import EXIT_CUT_SHORT, Service
from mikrobi.runtime.signals import StopRelay

from .conftest import RunVirtual


@pytest.fixture
def armed() -> list[float]:
    return []


@pytest.fixture
def relay(armed: list[float]) -> StopRelay:
    relay = StopRelay(armed.append, 7)
    relay.install()
    return relay


def test_signals_before_the_loop_are_delivered_once_connected(
    relay: StopRelay, armed: list[float], virtual: RunVirtual
) -> None:
    delivered: list[None] = []
    os.kill(os.getpid(), signal.SIGTERM)
    os.kill(os.getpid(), signal.SIGINT)
    assert armed == [7]  # At once and only for the first signal, with no loop running.

    async def scenario() -> None:
        relay.connect(lambda: delivered.append(None))
        assert len(delivered) == 2
        await asyncio.sleep(1)
        assert len(delivered) == 2
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(1)
        assert len(delivered) == 3

    virtual(scenario())
    os.kill(os.getpid(), signal.SIGTERM)  # The loop is closed now.
    assert len(delivered) == 3
    assert armed == [7]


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
