"""Offline OS measurement, separate from the process-denying pytest environment."""

import asyncio
import gc
import signal
from statistics import median
from time import monotonic_ns

from mikrobi.runtime_workers.process import prewarm


async def measure() -> int:
    # Only the synthetic child needs to ignore TERM. Restore the caller's mask
    # immediately after the exec handshake, including on prewarm failure.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        child = await prewarm(signal.pause)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
    try:
        child.start()
        assert await child.entered()
        start = monotonic_ns()
        child.terminate()
    finally:
        child.kill()
        status = await child.wait()
    elapsed = (monotonic_ns() - start + 999) // 1_000
    assert status == -signal.SIGKILL
    return elapsed


async def main() -> None:
    async with asyncio.timeout(60):
        child = await prewarm(gc.enable)
        child.start()
        assert await child.entered() and await child.wait() == 0
        samples = sorted([await measure() for _ in range(100)])
        failures = sum(us > 100_000 for us in samples)
        print(len(samples), failures, median(samples), samples[94], samples[98], samples[-1])
        assert failures == 0


if __name__ == "__main__":
    asyncio.run(main())
